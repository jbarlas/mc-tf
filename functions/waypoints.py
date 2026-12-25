"""Waypoints: named places on the world map, per world.

Where they come from
  * In the game, anyone on the allowlist types ``!save <name>`` (also ``!unsave <name>`` and
    ``!waypoints``) in chat. The VM agent (scripts/mc-agent.py) handles that and is the only
    writer of the *game list*.
  * On the page, the signed-in owner and moderators drop pins and remove any waypoint. The page
    is the only writer of the *page file*. Friends (the link, no account) only read.

Where they are kept: three things, one writer each
  ====================================  ==============  ==========================================
  what                                  only writer     readers
  ====================================  ==============  ==========================================
  /mnt/world/mc-waypoints/<world>.json  the VM agent    the agent; published as guest attribute
  (the game list, on the world disk)                    mc/waypoints while the VM runs
  maps/<world>/waypoints-game.json      the backup      the page, while the VM is off
  (a copy of that guest attribute)      function
  maps/<world>/waypoints-page.json      the page        the page
  (pins, and removals made on the page)
  ====================================  ==============  ==========================================
  plus the VM metadata key ``mc-waypoints`` (written only by the page, read by the agent): for
  each world, the ids of game waypoints removed on the page that the agent hasn't dropped yet,
  and how many pins the page holds (they count toward the world limit).
  A deleted world's two bucket objects stay (a few kB); nothing in them is shown again.

  Why one writer each: the VM has no service account, so it can't write to the bucket, and the
  page must answer while the VM is off. With a single writer per object nothing ever has to be
  merged on write, so there is no lost update to guard against: the page merges on *read*.
  The copy in the bucket is made by the backup function, which already reads the VM's guest
  attributes every minute for the saved logs (and once more when the page stops the VM).

Nothing here is trusted: the game list comes from the VM and is cleaned row by row before use
(clean_game), the page file is cleaned again on every read (clean_page), and what the browser
sends is validated before anything is stored. Names are 1-24 characters of letters, digits,
space, ``-``, ``_`` and ``'``: nothing that means anything to HTML, JSON or the game console.
The map screen must still write them with textContent. Keep the rules identical to
scripts/mc-agent.py (tests/test_waypoints.py compares them).

The JSON the map screen draws (GET /api/map/waypoints, and the answer to add and remove)::

    {"world": "world",            # the world these belong to
     "live": true,                # the game list came straight from the running server
     "at": 1798000000,            # when the game list was last written (null: none known)
     "limits": {"per_player": 100, "per_world": 1000, "name_max": 24},
     "can": {"add": false, "remove": false},      # this caller, checked again on the server
     "waypoints": [
       {"id": "g1a2b3c4d",        # "g...": saved in the game, "p...": a pin from the page
        "name": "peaking mountain",
        "by": "mossy_fox",        # the player; for a pin "the owner" or "a moderator"; null
                                  # for a friend when show_online_names_to_friends is off
        "via": "game",            # or "page"
        "role": null,             # for a pin: "owner" or "moderator" (never an address)
        "dim": "overworld",       # or "the_nether", "the_end"
        "x": -50, "y": 118, "z": -230,            # whole blocks; y is null for a pin without one
        "at": 1798000000,         # when it was made
        "removable": false}]}     # may this caller remove it on the page

  POST /api/map/waypoints/add     {"name", "dim", "x", "z", "y"?, "world"?}   owner, moderators
  POST /api/map/waypoints/remove  {"id", "world"?}                            owner, moderators
  GET  /api/map/waypoints[?world=]                                            anyone with the key
  ("world" other than the current one: the owner only.)
"""

import hashlib
import json
import re
import secrets
import threading
import time
from urllib.parse import quote

# ---- the rules (keep identical to scripts/mc-agent.py) -----------------------------------
NAME_RE = re.compile(r"[A-Za-z0-9 _'\-]{1,24}\Z")
PLAYER_RE = re.compile(r"[A-Za-z0-9_]{3,16}\Z")
WORLD_RE = re.compile(r"[a-z0-9][a-z0-9-]{1,31}\Z")
ID_RE = re.compile(r"[gp][0-9a-f]{8}\Z")
DIMS = ("overworld", "the_nether", "the_end")
MAX_XZ = 30_000_000               # the game's own world border
MIN_Y, MAX_Y = -2048, 4096        # far past any build height; a flying player is still inside
NAME_MAX = 24
DEFAULT_PER_PLAYER, DEFAULT_PER_WORLD = 100, 1000
HARD_PER_PLAYER, HARD_PER_WORLD = 1000, 2000   # what the settings may be raised to (variables.tf)
MAX_GONE = 200                    # removals handed to the agent per world at a time
MAX_DOC = 262144                  # bytes: the most a guest attribute value can hold
SYNC_KEY = "mc-waypoints"         # the VM metadata key (page -> agent)
CLOCK_SKEW = 120                  # seconds a time from the VM may be ahead of ours
STAFF_NAMES = {"owner": "the owner", "moderator": "a moderator"}
NAME_RULES = "A name is 1 to 24 letters, numbers, spaces, - _ or '."


def _int(v, lo, hi):
    return v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else None


def limit(raw, default, hard):
    """A limit setting (environment variable or metadata): a whole number from 1 to `hard`."""
    try:
        n = default if isinstance(raw, (bool, float)) else int(raw)
    except (TypeError, ValueError):
        return default
    return n if 1 <= n <= hard else default


def clean_name(text):
    """The name with runs of spaces made one, or None. Refused, never repaired, otherwise
    (a tab or a line break is not a space)."""
    if not isinstance(text, str) or len(text) > 200:
        return None
    text = " ".join(part for part in text.split(" ") if part)
    return text if NAME_RE.fullmatch(text) else None


def clean_place(dim, x, y, z, need_y=True):
    """(dim, x, y, z) if it is a real place, else None. y may be None unless need_y."""
    if dim not in DIMS or _int(x, -MAX_XZ, MAX_XZ) is None or _int(z, -MAX_XZ, MAX_XZ) is None:
        return None
    if y is None and not need_y:
        return dim, x, None, z
    return (dim, x, y, z) if _int(y, MIN_Y, MAX_Y) is not None else None


def clean_game(v, most=HARD_PER_WORLD):
    """The game list as the agent wrote it, cleaned: {"world", "at", "list": [dict]} or None.

    A row is [id, name, player, dim, x, y, z, at]. Bad rows are dropped, and so is a second row
    with an id, or a (player, name) pair, already seen.
    """
    if not isinstance(v, dict) or v.get("v") != 1 or not isinstance(v.get("list"), list):
        return None
    world, at = v.get("world"), _int(v.get("at"), 1, 2**40)
    if not isinstance(world, str) or not WORLD_RE.fullmatch(world) or at is None:
        return None
    rows, ids, names = [], set(), set()
    for row in v["list"][:most * 2]:
        if not isinstance(row, list) or len(row) != 8 or len(rows) >= most:
            continue
        wid, name, by, dim, x, y, z, made = row
        if not (isinstance(wid, str) and ID_RE.fullmatch(wid) and wid[0] == "g" and wid not in ids
                and isinstance(name, str) and clean_name(name) == name
                and isinstance(by, str) and PLAYER_RE.fullmatch(by)
                and clean_place(dim, x, y, z) and _int(made, 1, 2**40) is not None):
            continue
        key = (by.lower(), name.lower())
        if key in names:
            continue
        ids.add(wid)
        names.add(key)
        rows.append({"id": wid, "name": name, "by": by, "dim": dim, "x": x, "y": y, "z": z, "at": made})
    return {"world": world, "at": at, "list": rows}


def game_wire(doc):
    """clean_game's result back in the form it is stored and published in."""
    return {"v": 1, "world": doc["world"], "at": doc["at"],
            "list": [[w["id"], w["name"], w["by"], w["dim"], w["x"], w["y"], w["z"], w["at"]] for w in doc["list"]]}


def empty_page():
    return {"pins": [], "gone": {}}


def clean_page(v, most=HARD_PER_WORLD):
    """The page's own file, cleaned: {"pins": [dict], "gone": {game id: when removed}}.

    A pin is [id, name, role, dim, x, y or null, z, at].
    """
    out = empty_page()
    if not isinstance(v, dict) or v.get("v") != 1:
        return out
    ids, names = set(), set()
    for row in (v.get("pins") if isinstance(v.get("pins"), list) else [])[:most * 2]:
        if not isinstance(row, list) or len(row) != 8 or len(out["pins"]) >= most:
            continue
        wid, name, role, dim, x, y, z, made = row
        if not (isinstance(wid, str) and ID_RE.fullmatch(wid) and wid[0] == "p" and wid not in ids
                and isinstance(name, str) and clean_name(name) == name and role in STAFF_NAMES
                and clean_place(dim, x, y, z, need_y=False) and _int(made, 1, 2**40) is not None):
            continue
        key = (role, name.lower())
        if key in names:
            continue
        ids.add(wid)
        names.add(key)
        out["pins"].append({"id": wid, "name": name, "role": role, "dim": dim, "x": x, "y": y, "z": z, "at": made})
    gone = v.get("gone") if isinstance(v.get("gone"), dict) else {}
    for wid, when in list(gone.items())[:most * 2]:
        if isinstance(wid, str) and ID_RE.fullmatch(wid) and wid[0] == "g" and _int(when, 1, 2**40) is not None:
            out["gone"][wid] = when
    return out


def page_wire(world, doc):
    return {"v": 1, "world": world,
            "pins": [[p["id"], p["name"], p["role"], p["dim"], p["x"], p["y"], p["z"], p["at"]] for p in doc["pins"]],
            "gone": doc["gone"]}


def parse_sync(raw):
    """The metadata key the page hands the agent: {world: {"gone": [ids], "pins": n, "since": t}}.
    `since` is the world's `created` time: the agent ignores an entry written for an earlier
    world of the same name. Never raises."""
    try:
        v = json.loads(raw) if isinstance(raw, str) and len(raw) <= MAX_DOC else None
    except (ValueError, RecursionError):
        return {}
    worlds = v.get("worlds") if isinstance(v, dict) and v.get("v") == 1 else None
    out = {}
    for world, e in list(worlds.items())[:50] if isinstance(worlds, dict) else ():
        if not (isinstance(world, str) and WORLD_RE.fullmatch(world) and isinstance(e, dict)):
            continue
        gone = [g for g in (e.get("gone") if isinstance(e.get("gone"), list) else [])[:MAX_GONE]
                if isinstance(g, str) and ID_RE.fullmatch(g) and g[0] == "g"]
        out[world] = {"gone": gone, "pins": _int(e.get("pins"), 0, HARD_PER_WORLD) or 0,
                      "since": _int(e.get("since"), 0, 2**40) or 0}
    return out


def sync_wire(worlds):
    return json.dumps({"v": 1, "worlds": worlds}, separators=(",", ":"), sort_keys=True)


def since(rows, created):
    """Only what was made in this world: a deleted world's name can be used again, and the new
    world must start empty (its `created` time is in the page's settings)."""
    return [r for r in rows if r["at"] >= created] if created else list(rows)


def merged(game, page, removable, names=True):
    """One list for the map: the game's waypoints that weren't removed on the page, then the pins.
    names=False: the caller may not see player names, so who saved a waypoint is left out."""
    out = [{"id": w["id"], "name": w["name"], "by": w["by"] if names else None, "via": "game", "role": None, "dim": w["dim"],
            "x": w["x"], "y": w["y"], "z": w["z"], "at": w["at"], "removable": removable}
           for w in game if w["id"] not in page["gone"]]
    out += [{"id": p["id"], "name": p["name"], "by": STAFF_NAMES[p["role"]], "via": "page", "role": p["role"],
             "dim": p["dim"], "x": p["x"], "y": p["y"], "z": p["z"], "at": p["at"], "removable": removable}
            for p in page["pins"]]
    return sorted(out, key=lambda w: w["at"])   # oldest first; the sort keeps the order within one second


def game_object(world):
    return f"maps/{world}/waypoints-game.json"


def page_object(world):
    return f"maps/{world}/waypoints-page.json"


GCS_URL = "https://storage.googleapis.com"
CHANGES_PER_MINUTE = 10          # per signed-in account: tries, whether or not they changed anything
PAGE_CACHE_SECONDS = 60          # the page file, between writes (this instance is its only writer)
COPY_CACHE_SECONDS = 30          # the copy of the game list, while the VM is off
CATCH_UP_SECONDS = 60            # between tries to bring the metadata key up to date on a read


class _Names:
    """main.py's module globals, looked up when used (the tests swap some of them)."""

    def __init__(self, names):
        object.__setattr__(self, "_names", names)

    def __getattr__(self, name):
        return self._names[name]


class Page:
    """The start page's side: the three routes. `names` is main.py's globals()."""

    def __init__(self, names, bucket, per_player, per_world):
        self.m = _Names(names)
        self.bucket = bucket
        self.per_player = limit(per_player, DEFAULT_PER_PLAYER, HARD_PER_PLAYER)
        self.per_world = limit(per_world, DEFAULT_PER_WORLD, HARD_PER_WORLD)
        self.lock = threading.Lock()     # one change at a time (the page runs as one instance: page.tf)
        self.live = None                 # the game list in the last guest attribute read
        self._page = {}                  # world -> (time read, cleaned page file)
        self._copy = {}                  # world -> (time read, cleaned copy of the game list or None)
        self._changes = {}               # account -> times of its recent changes
        self._caught_up = {}             # world -> when the metadata key was last brought up to date on a read

    # -- reading ---------------------------------------------------------------------

    def seen(self, items):
        """Called with every guest attribute read (main._read_guest): keeps mc/waypoints."""
        raw = items.get(("mc", "waypoints"))
        doc = None
        if isinstance(raw, str) and len(raw) <= MAX_DOC:
            try:
                doc = clean_game(json.loads(raw), self.per_world)
            except (ValueError, RecursionError):
                doc = None
        if doc and doc["at"] > time.time() + CLOCK_SKEW:
            doc = None   # a time from the future would look fresh for ever, and newer than every removal
        self.live = doc

    def _get(self, name):
        """A JSON object from the bucket; None if it isn't there or isn't JSON."""
        try:
            return self.m._api("GET", f"{GCS_URL}/storage/v1/b/{self.bucket}/o/{quote(name, safe='')}",
                               params={"alt": "media"})
        except (self.m.NotFound, ValueError):
            return None

    def _put(self, name, doc):
        self.m._api("POST", f"{GCS_URL}/upload/storage/v1/b/{self.bucket}/o",
                    params={"uploadType": "media", "name": name},
                    data=json.dumps(doc, separators=(",", ":")).encode(), headers={"Content-Type": "application/json"})

    def page_file(self, world, fresh=False):
        """The page's own file for `world`. Raises ComputeError if the bucket can't be read: a
        removal must never be forgotten because of a failed read."""
        if not self.bucket:
            return empty_page()
        hit = self._page.get(world)
        if hit and not fresh and time.time() - hit[0] < PAGE_CACHE_SECONDS:
            return hit[1]
        doc = clean_page(self._get(page_object(world)), self.per_world)
        self._remember(self._page, world, doc)
        return doc

    @staticmethod
    def _remember(cache, world, value):
        if len(cache) > 64:
            cache.clear()
        cache[world] = (time.time(), value)

    def game_list(self, world, inst, gs):
        """(cleaned game list or None, live?) for `world`."""
        m, live = self.m, self.live
        if (live and live["world"] == world and m.guest_fresh(inst, gs)
                and time.time() - live["at"] < m.STATE_FRESH
                and live["at"] >= m._parse_ts(inst.get("lastStartTimestamp"))):
            return live, True
        if not self.bucket:
            return None, False
        hit = self._copy.get(world)
        if hit and time.time() - hit[0] < COPY_CACHE_SECONDS:
            return hit[1], False
        try:
            raw = self._get(game_object(world))
            doc = clean_game(raw, self.per_world) if raw is not None else None
        except m.ComputeError as exc:
            m.log_event("warn", f"waypoints: saved game list: {exc}")
            return (hit[1] if hit else None), False
        if doc and doc["world"] != world:
            doc = None
        self._remember(self._copy, world, doc)
        return doc, False

    def _where(self, role, asked):
        """(inst, cfg, gs, world, created) for a request, or the (code, body) refusal."""
        m = self.m
        inst = m.get_instance()
        cfg, _ = m.load_config(inst)
        gs = m.guest_state() if inst.get("status") == "RUNNING" else None
        world = cfg["world"]
        if asked is not None and asked != world:
            if not m.may(role, "worlds.detail"):
                return 403, {"error": "Only the owner can look at another world's waypoints."}
            if not isinstance(asked, str) or not WORLD_RE.fullmatch(asked) or asked not in m._known_worlds(cfg, gs):
                return 404, {"error": "There's no world with that name."}
            world = asked
        created = (cfg["worlds"].get(world) or {}).get("created") or 0
        return inst, cfg, gs, world, created

    def _view(self, role, world, created, game, live, page):
        m = self.m
        rows = since(game["list"], created) if game else []
        page = {"pins": since(page["pins"], created), "gone": page["gone"]}
        return {"world": world, "live": live, "at": game["at"] if game else None,
                "limits": {"per_player": self.per_player, "per_world": self.per_world, "name_max": NAME_MAX},
                "can": {"add": bool(self.bucket) and m.may(role, "waypoints.add"),
                        "remove": bool(self.bucket) and m.may(role, "waypoints.remove")},
                # Player names follow the rule for who is online: friends see them only if the
                # owner's setting says so (main.describe does the same).
                "waypoints": merged(rows, page, bool(self.bucket) and m.may(role, "waypoints.remove"),
                                    names=m.may(role, "online.names") or m.SHOW_ONLINE_NAMES)}

    def list(self, role, asked=None):
        """GET /api/map/waypoints: everyone who may open the page (the role is never None here)."""
        where = self._where(role, asked)
        if len(where) == 2:
            return where
        inst, _, gs, world, created = where
        game, live = self.game_list(world, inst, gs)
        page = self.page_file(world)
        self._catch_up(world, created, inst, game, page)
        return 200, self._view(role, world, created, game, live, page)

    def _entry(self, page, created):
        """What the agent should know about one world: the oldest removals it hasn't carried out
        (past MAX_GONE the rest follow as those are done), the pin count, and which world."""
        oldest = sorted(page["gone"], key=lambda g: (page["gone"][g], g))[:MAX_GONE]
        return {"gone": sorted(oldest), "pins": len(page["pins"]), "since": created}

    def _catch_up(self, world, created, inst, game, page):
        """If the metadata key is behind the page file (a write to it failed, or the agent has
        worked through its first MAX_GONE removals), write it again. At most once a minute a
        world, and never while a change is being made."""
        if not self.bucket:
            return
        page = self._tidy({"pins": since(page["pins"], created), "gone": page["gone"]}, game)
        want = self._entry(page, created)
        now = parse_sync(self.m.metadata_items(inst).get(SYNC_KEY)).get(world) or {"gone": [], "pins": 0, "since": created}
        if dict(now, gone=sorted(now["gone"])) == want or time.time() - self._caught_up.get(world, 0) < CATCH_UP_SECONDS:
            return
        if not self.lock.acquire(blocking=False):
            return
        try:
            if len(self._caught_up) > 64:
                self._caught_up.clear()
            self._caught_up[world] = time.time()
            self._tell_agent(world, page, created)
        finally:
            self.lock.release()

    # -- changing (signed-in owner and moderators) -----------------------------------------

    def _limited(self, now):
        who = self.m.caller_account() or "(no account)"
        recent = [t for t in self._changes.get(who, []) if now - t < 60]
        if len(self._changes) > 200:
            self._changes.clear()
        if len(recent) >= CHANGES_PER_MINUTE:
            self._changes[who] = recent
            return 429, {"error": f"That's {CHANGES_PER_MINUTE} tries in a minute. Wait a moment."}
        self._changes[who] = recent + [now]
        return None

    def _begin(self, role, perm, what, body):
        no = self.m.denied(role, perm, what)
        if no:
            return no
        if not self.bucket:
            return 409, {"error": "Waypoints can't be changed on the page: its storage isn't set up."}
        return None

    def add(self, role, body):
        """POST /api/map/waypoints/add: drop a pin. The maker stored is the role, never an address."""
        no = self._begin(role, "waypoints.add", "drop pins on the map", body)
        if no:
            return no
        name = clean_name(body.get("name"))
        if not name:
            return 400, {"error": NAME_RULES}
        place = clean_place(body.get("dim"), body.get("x"), body.get("y"), body.get("z"), need_y=False)
        if not place:
            return 400, {"error": "That isn't a place in the world: whole numbers, in one of the three dimensions."}
        with self.lock:
            limited = self._limited(time.time())
            if limited:
                return limited
            where = self._where(role, body.get("world"))
            if len(where) == 2:
                return where
            inst, cfg, gs, world, created = where
            page = self.page_file(world, fresh=True)
            game, live = self.game_list(world, inst, gs)
            pins = since(page["pins"], created)
            if any(p["role"] == role and p["name"].lower() == name.lower() for p in pins):
                return 409, {"error": "There is already a pin called that."}
            shown = [w for w in (since(game["list"], created) if game else []) if w["id"] not in page["gone"]]
            if len(pins) + len(shown) >= self.per_world:
                return 409, {"error": f"This world has {self.per_world} waypoints. Remove one first."}
            used = {p["id"] for p in page["pins"]}
            wid = next(i for i in iter(lambda: "p" + secrets.token_hex(4), None) if i not in used)
            dim, x, y, z = place
            pin = {"id": wid, "name": name, "role": role, "dim": dim, "x": x, "y": y, "z": z, "at": int(time.time())}
            page = self._tidy({"pins": pins + [pin], "gone": page["gone"]}, game)
            self._save(world, page)
            synced = self._tell_agent(world, page, created)
        out = self._view(role, world, created, game, live, page)
        return 200, {"message": "Saved." + ("" if synced else self.LATER),
                     "waypoint": next(w for w in out["waypoints"] if w["id"] == wid), **out}

    LATER = " The game hears about it within a few minutes."

    def remove(self, role, body):
        """POST /api/map/waypoints/remove: any waypoint, as moderation. A pin is deleted; a game
        waypoint is hidden here at once and the agent is told to drop it."""
        no = self._begin(role, "waypoints.remove", "remove waypoints on the map", body)
        if no:
            return no
        wid = body.get("id")
        if not isinstance(wid, str) or not ID_RE.fullmatch(wid):
            return 400, {"error": "Bad request."}
        with self.lock:
            limited = self._limited(time.time())
            if limited:
                return limited
            where = self._where(role, body.get("world"))
            if len(where) == 2:
                return where
            inst, cfg, gs, world, created = where
            page = self.page_file(world, fresh=True)
            game, live = self.game_list(world, inst, gs)
            pins = since(page["pins"], created)
            gone = dict(page["gone"])
            if wid[0] == "p":
                if not any(p["id"] == wid for p in pins):
                    return 404, {"error": "That waypoint is already gone."}
                pins = [p for p in pins if p["id"] != wid]
            else:
                rows = since(game["list"], created) if game else []
                if wid in gone or not any(w["id"] == wid for w in rows):
                    return 404, {"error": "That waypoint is already gone."}
                gone[wid] = int(time.time())
            page = self._tidy({"pins": pins, "gone": gone}, game, keep=wid)
            self._save(world, page)
            synced = self._tell_agent(world, page, created)
        return 200, {"message": "Removed." + ("" if synced else self.LATER),
                     **self._view(role, world, created, game, live, page)}

    def _tidy(self, page, game, keep=None):
        """Forget removals the agent has carried out: its list is newer and no longer has them."""
        gone = page["gone"]
        if game and game["at"] <= time.time() + CLOCK_SKEW:
            have = {w["id"] for w in game["list"]}
            gone = {g: t for g, t in gone.items() if g == keep or g in have or game["at"] <= t + 5}
        if len(gone) > self.per_world:   # can't happen while the game list is capped; bounded anyway
            gone = dict(sorted(gone.items(), key=lambda kv: kv[1])[-self.per_world:])
        return {"pins": page["pins"], "gone": gone}

    def _save(self, world, page):
        self._put(page_object(world), page_wire(world, page))
        self._remember(self._page, world, page)

    def _tell_agent(self, world, page, created):
        """Bring the metadata key up to date for `world`. False if that failed: the page file is
        saved and the map is right either way, and a later read of the list tries again (_catch_up)."""
        m = self.m
        try:
            with m._action_lock:
                inst = m.get_instance()   # again: the fingerprint must be current
                cfg, _ = m.load_config(inst)
                now = parse_sync(m.metadata_items(inst).get(SYNC_KEY))
                want = {w: e for w, e in now.items() if w in cfg["worlds"] or w == cfg["world"]}
                want[world] = self._entry(page, created)
                want = {w: e for w, e in want.items() if e["gone"] or e["pins"]}
                if want == {w: dict(e, gone=sorted(e["gone"])) for w, e in now.items()}:
                    return True
                m.set_metadata_key(inst, SYNC_KEY, sync_wire(want))
            return True
        except m.ComputeError as exc:
            m.log_event("warn", f"waypoints: the agent wasn't told: {exc}")
            return False


def save_copy(names, state, inst):
    """The backup function's part: copy the running VM's game list (guest attribute mc/waypoints)
    into the bucket, if it changed. `state` is this instance's memory: world -> digest saved.
    Called once a minute with the log save (main.save_logs), which has just read `inst`."""
    m = _Names(names)
    if not m.LOGS_BUCKET:
        return False
    start = int(m._parse_ts(inst.get("lastStartTimestamp")))
    if inst.get("status") not in ("RUNNING", "STOPPING") or start <= 0:
        return False
    try:
        r = m._api("GET", f"{m.INSTANCE_URL}/getGuestAttributes?variableKey=mc%2Fwaypoints", timeout=8)
        raw = r.get("variableValue")
        doc = clean_game(json.loads(raw)) if isinstance(raw, str) and len(raw) <= MAX_DOC else None
    except (m.NotFound, ValueError, RecursionError):
        return False
    if not doc or doc["at"] < start or doc["at"] > time.time() + CLOCK_SKEW:
        return False   # nothing yet, left over from before this boot, or a time that can't be right
    if doc["world"] != m.load_config(inst)[0]["world"]:
        return False   # the VM only ever speaks for the current world: no other world's copy is touched
    wire = game_wire(doc)
    digest = hashlib.sha256(json.dumps(wire["list"]).encode()).hexdigest()
    if state.get(doc["world"]) == digest:
        return False
    m.gcs_put(game_object(doc["world"]), wire)
    if len(state) > 64:
        state.clear()
    state[doc["world"]] = digest
    return True
