"""Waypoints: named places on the world map, per world.

Where they come from
  * In the game, anyone on the allowlist types ``!save [name] [+option ...]`` (also ``!home``,
    ``!wp``, ``!unsave <name>`` and ``!waypoints``) in chat. The VM agent (scripts/mc-agent.py)
    handles that and is the only writer of the *game list*.
  * On the page, the signed-in owner and moderators drop pins, remove any waypoint and change
    any waypoint's name, icon and display. The page is the only writer of the *page file*. Friends
    (the link, no account) only read.

Icon and display
  Every waypoint has an icon (one of ICONS, a fixed set drawn for this project) and a display
  ("prominent": large, named at every zoom; "normal"). They are independent. A *preset* is a
  word of the world (``+home``) that fills the two in when a waypoint is made, and names it if
  the player typed no name; the waypoint does not remember its preset. Presets are stored with
  each world's settings (``presets``; none stored means DEFAULT_PRESETS) and only the owner edits
  them. A waypoint saved without a name is stored with ``auto`` set and only the plain part of
  its name ("home"): "mossy_fox's home" is put together when it is shown, and only for someone
  who may see who made it.
  The maker changes their own in the game (``!wp <name> +option``, and ``!wp <name> = <new
  name>`` to rename it). When the owner or a moderator changes a game waypoint on the page, the page keeps the change in its own file
  (``edits``) and shows it at once; the agent is told through the metadata key and writes it
  into the game list, stamping the row with the change's time so the page knows it arrived.
  A change is [icon, display, when], plus the new name when it renames: a renamed row loses
  ``auto`` (it is called what was typed). Only a rename has the fourth field, so a reader from
  before renames (a rollback) drops just the renames still on their way, never an icon change.

Where they are kept: three things, one writer each
  ====================================  ==============  ==========================================
  what                                  only writer     readers
  ====================================  ==============  ==========================================
  /mnt/world/mc-waypoints/<world>.json  the VM agent    the agent; published as guest attribute
  (the game list, on the world disk)                    mc/waypoints while the VM runs
  maps/<world>/waypoints-game.json      the backup      the page, while the VM is off
  (a copy of that guest attribute)      function
  maps/<world>/waypoints-page.json      the page        the page
  (pins, and the removals and name/icon/
  display changes made on the page)
  ====================================  ==============  ==========================================
  plus the VM metadata key ``mc-waypoints`` (written only by the page, read by the agent): for
  each world, the ids of game waypoints removed on the page that the agent hasn't dropped yet,
  the name/icon/display changes it hasn't written yet, and how many pins the page holds (they count
  toward the world limit).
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
     "can": {"add": false, "remove": false, "edit": false},   # this caller, checked again on the server
     "waypoints": [
       {"id": "g1a2b3c4d",        # "g...": saved in the game, "p...": a pin from the page
        "name": "peaking mountain",   # one saved without a name: "mossy_fox's home", or just
                                  # "home" for someone who may not see who made it
        "icon": "pin",            # one of ICONS
        "display": "normal",      # or "prominent"
        "by": "mossy_fox",        # the player; for a pin the owner's Minecraft name
                                  # (OWNER_MINECRAFT_NAME) or the one linked now to the moderator who
                                  # dropped it, else "the owner" or "a moderator" (pin_by); null
                                  # for a friend when show_online_names_to_friends is off
        "via": "game",            # or "page"
        "role": null,             # for a pin: "owner" or "moderator" (never an address)
        "dim": "overworld",       # or "the_nether", "the_end"
        "x": -50, "y": 118, "z": -230,            # whole blocks; y is null for a pin without one
        "ysrc": null,             # "surface": a pin's y, read from the drawn map's heights
        "at": 1798000000,         # when it was made
        "removable": false,       # may this caller remove it on the page
        "editable": false}],      # may this caller change its icon and display on the page
     "pin_as": "OwnerName"}       # what a pin this caller drops is shown as (null: may not drop)

  A friend who may not see player names (show_online_names_to_friends off) is sent no waypoint
  whose icon is "home", whoever made it: a home says where somebody lives.

  POST /api/map/waypoints/add     {"name", "dim", "x", "z", "icon"?, "display"?, "world"?}   owner, moderators
  POST /api/map/waypoints/edit    {"id", "icon"?, "display"?, "world"?}       owner, moderators
  POST /api/map/waypoints/remove  {"id", "world"?}                            owner, moderators
  GET  /api/map/waypoints[?world=]                                            anyone with the key
  GET  /api/map/height?dim=&x=&z=[&world=]   {"y": 74 or null}                owner, moderators
  POST /api/world/presets         {"name", "presets": [[word, icon, display, name]] or null}   the owner
  ("world" other than the current one: the owner only.) The page never sends a pin's y: the
  server reads it from the heights the renderer keeps beside each tile (none in the Nether, and
  none where nothing is drawn yet).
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
HARD_PER_PLAYER, HARD_PER_WORLD = 1000, 1500   # what the settings may be raised to (waypoints.tf): the list must fit MAX_DOC
MAX_GONE = 200                    # removals handed to the agent per world at a time
MAX_DOC = 262144                  # bytes: the most a guest attribute value can hold
SYNC_KEY = "mc-waypoints"         # the VM metadata key (page -> agent)
CLOCK_SKEW = 120                  # seconds a time from the VM may be ahead of ours
STAFF_NAMES = {"owner": "the owner", "moderator": "a moderator"}
# Which moderator dropped a pin: "k:" + 16 hex of a hash of their account (maker_key), never the
# address. Kept beside the pins (the page file's "makers"), so the pin rows keep the 10 fields every
# earlier reader takes. A Minecraft name there (or as an 11th field of a row) is a pin from before keys.
MAKER_RE = re.compile(r"k:[0-9a-f]{16}\Z")
NAME_RULES = "A name is 1 to 24 letters, numbers, spaces, - _ or '."
# Icons: a fixed set, drawn for this project (functions/static/maptools.js). No upload, so there
# is no picture to check and nothing of Mojang's can get in.
ICONS = ("pin", "home", "base", "portal", "farm", "mine", "village", "loot",
         "star", "heart", "skull", "tree", "fish", "gem")
DISPLAYS = ("normal", "prominent")
DISPLAY_WORDS = {"big": "prominent", "normal": "normal"}   # the +options that set the display
WORD_RE = re.compile(r"[a-z0-9]{1,12}\Z")                  # a preset's word, and any +option
MAX_PRESETS = 12
OWNED = "{player}'s "             # a preset's default name may start with this, and only start
PRESET_NAME_MAX = 20              # the rest of it: room for " 2", " 3" when the name is taken
HIDDEN_ICON = "home"              # never sent to a friend who may not see player names
# [word, icon, display, name when none is typed]: what a world has until its owner changes them.
DEFAULT_PRESETS = (("home", "home", "prominent", "{player}'s home"), ("base", "base", "normal", "base"),
                   ("portal", "portal", "normal", "portal"), ("farm", "farm", "normal", "farm"),
                   ("mine", "mine", "normal", "mine"), ("village", "village", "normal", "village"),
                   ("loot", "loot", "normal", "loot"))
PRESET_RULES = ("A preset is a word of 1 to 12 small letters or numbers (not big or normal, and no word twice), "
                "an icon, a display, and a name of 1 to 20 letters, numbers, spaces, - _ or ' "
                "that may start with {player}'s. At most 12.")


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


def clean_preset_name(text):
    """A preset's default name as (name, owned), or None. owned: it started with "{player}'s "."""
    if not isinstance(text, str) or len(text) > 200:
        return None
    owned = text.startswith(OWNED)
    name = clean_name(text[len(OWNED):] if owned else text)
    return (name, owned) if name and len(name) <= PRESET_NAME_MAX else None


def clean_presets(v):
    """A world's presets, [[word, icon, display, name]], or None if anything about them is wrong
    (refused whole, never repaired)."""
    if not isinstance(v, (list, tuple)) or len(v) > MAX_PRESETS:
        return None
    out, seen = [], set()
    for p in v:
        if not isinstance(p, (list, tuple)) or len(p) != 4 or not all(isinstance(f, str) for f in p):
            return None
        word, icon, display, name = p
        got = clean_preset_name(name)
        if (not WORD_RE.fullmatch(word) or word in DISPLAY_WORDS or word in seen
                or icon not in ICONS or display not in DISPLAYS or not got):
            return None
        seen.add(word)
        out.append([word, icon, display, (OWNED if got[1] else "") + got[0]])
    return out


def presets_of(settings):
    """The presets of a world's settings: its own, or the ones every world starts with."""
    own = clean_presets(settings.get("presets")) if isinstance(settings, dict) and "presets" in settings else None
    return own if own is not None else [list(p) for p in DEFAULT_PRESETS]


def shown_name(name, by, auto, names=True):
    """A waypoint's name as it is shown: one saved without a name carries its maker's, but only
    for someone who may see who made it."""
    return f"{by}'s {name}" if auto and names and by else name


def clean_place(dim, x, y, z, need_y=True):
    """(dim, x, y, z) if it is a real place, else None. y may be None unless need_y."""
    if dim not in DIMS or _int(x, -MAX_XZ, MAX_XZ) is None or _int(z, -MAX_XZ, MAX_XZ) is None:
        return None
    if y is None and not need_y:
        return dim, x, None, z
    return (dim, x, y, z) if _int(y, MIN_Y, MAX_Y) is not None else None


def clean_game(v, most=HARD_PER_WORLD):
    """The game list as the agent wrote it, cleaned: {"world", "at", "list": [dict]} or None.

    A row is [id, name, player, dim, x, y, z, at, icon, display, auto, edited]: auto is 1 for
    one saved without a name (see shown_name), edited the time of the last change from the page
    the agent wrote into it (0: none). A row of the first eight, as stored before icons, is a
    pin icon shown normal. Bad rows are dropped, and so is a second row with an id, or a
    (player, name) pair, already seen.
    """
    if not isinstance(v, dict) or v.get("v") != 1 or not isinstance(v.get("list"), list):
        return None
    world, at = v.get("world"), _int(v.get("at"), 1, 2**40)
    if not isinstance(world, str) or not WORLD_RE.fullmatch(world) or at is None:
        return None
    rows, ids, names = [], set(), set()
    for row in v["list"][:most * 2]:
        if not isinstance(row, list) or len(row) not in (8, 12) or len(rows) >= most:
            continue
        wid, name, by, dim, x, y, z, made = row[:8]
        icon, display, auto, edited = row[8:] or ["pin", "normal", 0, 0]
        if not (isinstance(wid, str) and ID_RE.fullmatch(wid) and wid[0] == "g" and wid not in ids
                and isinstance(name, str) and clean_name(name) == name
                and isinstance(by, str) and PLAYER_RE.fullmatch(by)
                and clean_place(dim, x, y, z) and _int(made, 1, 2**40) is not None
                and isinstance(icon, str) and icon in ICONS and isinstance(display, str) and display in DISPLAYS
                and _int(auto, 0, 1) is not None and _int(edited, 0, 2**40) is not None):
            continue
        key = (by.lower(), name.lower())
        if key in names:
            continue
        ids.add(wid)
        names.add(key)
        rows.append({"id": wid, "name": name, "by": by, "dim": dim, "x": x, "y": y, "z": z, "at": made,
                     "icon": icon, "display": display, "auto": auto, "edited": edited})
    return {"world": world, "at": at, "list": rows}


def game_wire(doc):
    """clean_game's result back in the form it is stored and published in."""
    return {"v": 1, "world": doc["world"], "at": doc["at"],
            "list": [[w["id"], w["name"], w["by"], w["dim"], w["x"], w["y"], w["z"], w["at"],
                      w["icon"], w["display"], w["auto"], w["edited"]] for w in doc["list"]]}


def empty_page():
    return {"pins": [], "gone": {}, "edits": {}}


def clean_page(v, most=HARD_PER_WORLD):
    """The page's own file, cleaned: {"pins": [dict], "gone": {game id: when removed},
    "edits": {game id: [icon, display, when changed]}}.

    A pin is [id, name, role, dim, x, y or null, z, at, icon, display] (the first eight, as
    stored before icons: a pin icon shown normal). "makers": {pin id: maker} says which moderator
    dropped one (MAKER_RE, or a Minecraft name from before keys). An 11th field (a moderator's
    Minecraft name) is read too: rows written for a few hours, before "makers"; the next save
    moves it there.
    """
    out = empty_page()
    if not isinstance(v, dict) or v.get("v") != 1:
        return out
    ids, names = set(), set()
    makers = v.get("makers") if isinstance(v.get("makers"), dict) else {}
    for row in (v.get("pins") if isinstance(v.get("pins"), list) else [])[:most * 2]:
        if not isinstance(row, list) or len(row) not in (8, 10, 11) or len(out["pins"]) >= most:
            continue
        wid, name, role, dim, x, y, z, made = row[:8]
        icon, display = row[8:10] or ["pin", "normal"]
        mc = row[10] if len(row) == 11 else None   # a moderator's linked Minecraft name when they dropped it
        if mc is not None and not (role == "moderator" and isinstance(mc, str) and PLAYER_RE.fullmatch(mc)):
            continue
        maker = makers.get(wid, mc) if role == "moderator" else None
        if not (maker is None or (isinstance(maker, str) and (MAKER_RE.fullmatch(maker) or PLAYER_RE.fullmatch(maker)))):
            maker = None   # a bad maker loses only the name, never the pin
        if not (isinstance(wid, str) and ID_RE.fullmatch(wid) and wid[0] == "p" and wid not in ids
                and isinstance(name, str) and clean_name(name) == name and isinstance(role, str) and role in STAFF_NAMES
                and clean_place(dim, x, y, z, need_y=False) and _int(made, 1, 2**40) is not None
                and isinstance(icon, str) and icon in ICONS and isinstance(display, str) and display in DISPLAYS):
            continue
        key = (role, name.lower())
        if key in names:
            continue
        ids.add(wid)
        names.add(key)
        out["pins"].append({"id": wid, "name": name, "role": role, "dim": dim, "x": x, "y": y, "z": z, "at": made,
                            "icon": icon, "display": display, **({"maker": maker} if maker else {})})
    gone = v.get("gone") if isinstance(v.get("gone"), dict) else {}
    for wid, when in list(gone.items())[:most * 2]:
        if isinstance(wid, str) and ID_RE.fullmatch(wid) and wid[0] == "g" and _int(when, 1, 2**40) is not None:
            out["gone"][wid] = when
    edits = v.get("edits") if isinstance(v.get("edits"), dict) else {}
    for wid, e in list(edits.items())[:most * 2]:
        e = clean_edit([wid] + e) if isinstance(e, list) else None
        if e and wid not in out["gone"] and len(out["edits"]) < most:
            out["edits"][wid] = e[1:]
    return out


def clean_edit(e):
    """[game id, icon, display, when] or [game id, icon, display, when, new name] as it is, or None."""
    if (isinstance(e, list) and len(e) in (4, 5) and isinstance(e[0], str) and ID_RE.fullmatch(e[0]) and e[0][0] == "g"
            and isinstance(e[1], str) and e[1] in ICONS and isinstance(e[2], str) and e[2] in DISPLAYS
            and _int(e[3], 1, 2**40) is not None
            and (len(e) == 4 or (isinstance(e[4], str) and clean_name(e[4]) == e[4]))):
        return e
    return None


def pending(edit, row):
    """Is this change from the page still to be written into the game's row? (The agent stamps
    the row with the time of the change it wrote; anything the maker does after that stands.)"""
    return bool(edit) and row["edited"] < edit[2]


def page_wire(world, doc):
    return {"v": 1, "world": world,
            "pins": [[p["id"], p["name"], p["role"], p["dim"], p["x"], p["y"], p["z"], p["at"], p["icon"], p["display"]]
                     for p in doc["pins"]],
            "gone": doc["gone"], "edits": doc["edits"],
            **({"makers": makers} if (makers := {p["id"]: p["maker"] for p in doc["pins"] if p.get("maker")}) else {})}


def parse_sync(raw):
    """The metadata key the page hands the agent:
    {world: {"gone": [ids], "pins": n, "since": t, "set": [[id, icon, display, when(, name)]]}}.
    `since` is the world's `created` time: the agent ignores an entry written for an earlier
    world of the same name. `set`: name/icon/display changes made on the page. Never raises."""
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
        sets, seen = [], set()
        for s in (e.get("set") if isinstance(e.get("set"), list) else [])[:MAX_GONE]:
            if clean_edit(s) and s[0] not in seen:
                seen.add(s[0])
                sets.append(s)
        out[world] = {"gone": gone, "pins": _int(e.get("pins"), 0, HARD_PER_WORLD) or 0,
                      "since": _int(e.get("since"), 0, 2**40) or 0, "set": sets}
    return out


def _same(entry):
    """A sync entry in one order, to compare two of them."""
    return dict(entry, gone=sorted(entry["gone"]), set=sorted(entry.get("set") or []))


def sync_wire(worlds):
    worlds = {w: {k: v for k, v in e.items() if k != "set" or v} for w, e in worlds.items()}   # no empty "set"
    return json.dumps({"v": 1, "worlds": worlds}, separators=(",", ":"), sort_keys=True)


def since(rows, created):
    """Only what was made in this world: a deleted world's name can be used again, and the new
    world must start empty (its `created` time is in the page's settings)."""
    return [r for r in rows if r["at"] >= created] if created else list(rows)


def looks(w, page):
    """(icon, display) of a game waypoint as the map shows it: the page's change, until the
    agent has written it into the row."""
    e = page["edits"].get(w["id"])
    return (e[0], e[1]) if pending(e, w) else (w["icon"], w["display"])


def renamed(w, page):
    """The name a game waypoint was given on the page, until the agent has written it; else None."""
    e = page["edits"].get(w["id"])
    return e[3] if pending(e, w) and len(e) > 3 else None


def called(w, page):
    """A game waypoint's (name, auto) as the map shows it."""
    new = renamed(w, page)
    return (new, 0) if new else (w["name"], w["auto"])


def maker_key(account, email_key):
    """A moderator's pins are kept as this, not their address: "k:" + 16 hex of a hash of the
    address as roles compare it (email_key), so a Gmail spelled two ways is one maker."""
    return "k:" + hashlib.sha256(b"mc-tf pin maker\0" + email_key(account).encode()).hexdigest()[:16]


def pin_by(p, owner_name=None, names=True, mods=None):
    """Who a pin is shown as, decided when it is shown: the owner's Minecraft name
    (OWNER_MINECRAFT_NAME, so every pin of theirs, old ones too, follows the setting), the name
    linked NOW to the moderator who dropped it (mods: {maker key or lowercased name: name}, built
    from the current roles), else "the owner" / "a moderator" (no name linked, somebody who is no
    longer a moderator, a pin from before makers were kept, or a caller who may not see names)."""
    if names and p["role"] == "owner" and owner_name:
        return owner_name
    maker = p.get("maker") if names and p["role"] == "moderator" else None
    if maker and mods:
        name = mods.get(maker if maker.startswith("k:") else maker.lower())
        if name:
            return name
    return STAFF_NAMES[p["role"]]


def merged(game, page, removable, names=True, editable=False, owner_name=None, mods=None):
    """One list for the map: the game's waypoints that weren't removed on the page, then the pins.
    names=False: the caller may not see player names, so who saved a waypoint is left out, a
    name made from the maker is only its plain part, and nothing with the home icon is sent.
    owner_name, mods: who pins are shown as (pin_by)."""
    out = []
    for w in game:
        icon, display = looks(w, page)
        if w["id"] in page["gone"] or (icon == HIDDEN_ICON and not names):
            continue
        name, auto = called(w, page)
        out.append({"id": w["id"], "name": shown_name(name, w["by"], auto, names), "icon": icon, "display": display,
                    "by": w["by"] if names else None, "via": "game", "role": None, "dim": w["dim"],
                    "x": w["x"], "y": w["y"], "z": w["z"], "ysrc": None, "at": w["at"],
                    "removable": removable, "editable": editable})
    for p in page["pins"]:
        if p["icon"] == HIDDEN_ICON and not names:
            continue
        out.append({"id": p["id"], "name": p["name"], "icon": p["icon"], "display": p["display"],
                    "by": pin_by(p, owner_name, names, mods), "via": "page", "role": p["role"], "dim": p["dim"],
                    "x": p["x"], "y": p["y"], "z": p["z"], "ysrc": None if p["y"] is None else "surface", "at": p["at"],
                    "removable": removable, "editable": editable})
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

    def owner_name(self, cfg):
        """OWNER_MINECRAFT_NAME as the allowlist spells it (the setting is kept lowercased), or None."""
        own = self.m.OWNER_MC_NAME
        return next((p["name"] for p in cfg["players"] if p["name"].lower() == own), own) if own else None

    def moderator_names(self, cfg):
        """{maker key: name, lowercased name: name} for every moderator with a Minecraft name linked
        now (Server settings > Roles, the web chat's link), spelled as the allowlist spells it. The
        roles keep names only for current moderators, so a former one's pins fall back to "a moderator"."""
        m = self.m
        spell = {p["name"].lower(): p["name"] for p in cfg["players"]}
        out = {}
        for e, n in m.page_roles()["names"].items():
            n = spell.get(n.lower(), n)
            out[maker_key(e, m.email_key)] = n
            out.setdefault(n.lower(), n)
        return out

    def linked_name(self, role, cfg):
        """What the caller's pins are shown as now: the owner's setting, or the name linked to this
        moderator's account. None if none."""
        if role == "owner":
            return self.owner_name(cfg)
        account = self.m.caller_account()
        if role != "moderator" or not account:
            return None
        return self.moderator_names(cfg).get(maker_key(account, self.m.email_key))

    def _view(self, role, world, created, game, live, page, cfg):
        m = self.m
        rows = since(game["list"], created) if game else []
        page = dict(page, pins=since(page["pins"], created))
        can = {p: bool(self.bucket) and m.may(role, "waypoints." + p) for p in ("add", "remove", "edit")}
        return {"world": world, "live": live, "at": game["at"] if game else None,
                "limits": {"per_player": self.per_player, "per_world": self.per_world, "name_max": NAME_MAX},
                "can": can,
                # Player names follow the rule for who is online: friends see them only if the
                # owner's setting says so (main.describe does the same).
                "waypoints": merged(rows, page, can["remove"], editable=can["edit"],
                                    names=m.may(role, "online.names") or m.SHOW_ONLINE_NAMES,
                                    owner_name=self.owner_name(cfg), mods=self.moderator_names(cfg)),
                # What a pin this caller drops is shown as (the New pin card says it); null for a friend.
                "pin_as": (self.linked_name(role, cfg) or STAFF_NAMES[role]) if can["add"] and role in STAFF_NAMES else None}

    def list(self, role, asked=None):
        """GET /api/map/waypoints: everyone who may open the page (the role is never None here)."""
        where = self._where(role, asked)
        if len(where) == 2:
            return where
        inst, cfg, gs, world, created = where
        game, live = self.game_list(world, inst, gs)
        page = self.page_file(world)
        self._catch_up(world, created, inst, game, page)
        return 200, self._view(role, world, created, game, live, page, cfg)

    def _entry(self, page, created):
        """What the agent should know about one world: the oldest removals it hasn't carried out
        (past MAX_GONE the rest follow as those are done), the pin count, and which world."""
        oldest = sorted(page["gone"], key=lambda g: (page["gone"][g], g))[:MAX_GONE]
        sets = sorted(([g] + e for g, e in page["edits"].items()), key=lambda s: (s[3], s[0]))[:MAX_GONE]
        return {"gone": sorted(oldest), "pins": len(page["pins"]), "since": created, "set": sorted(sets)}

    def _catch_up(self, world, created, inst, game, page):
        """If the metadata key is behind the page file (a write to it failed, or the agent has
        worked through its first MAX_GONE removals), write it again. At most once a minute a
        world, and never while a change is being made."""
        if not self.bucket:
            return
        page = self._tidy(dict(page, pins=since(page["pins"], created)), game)
        want = self._entry(page, created)
        now = parse_sync(self.m.metadata_items(inst).get(SYNC_KEY)).get(world) or {"gone": [], "pins": 0, "since": created, "set": []}
        if _same(now) == want or time.time() - self._caught_up.get(world, 0) < CATCH_UP_SECONDS:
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
        place = clean_place(body.get("dim"), body.get("x"), None, body.get("z"), need_y=False)
        if not place:
            return 400, {"error": "That isn't a place in the world: whole numbers, in one of the three dimensions."}
        icon, display = body.get("icon", "pin"), body.get("display", "normal")
        if not (isinstance(icon, str) and icon in ICONS and isinstance(display, str) and display in DISPLAYS):
            return 400, {"error": self.LOOKS}
        with self.lock:
            limited = self._limited(time.time())
            if limited:
                return limited
            where = self._where(role, body.get("world"))
            if len(where) == 2:
                return where
        inst, cfg, gs, world, created = where
        dim, x, _, z = place
        y = self._height(world, dim, x, z)      # a read of the bucket: not while the lock is held
        account = self.m.caller_account() if role == "moderator" else None
        with self.lock:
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
            pin = {"id": wid, "name": name, "role": role, "dim": dim, "x": x, "y": y, "z": z,
                   "at": int(time.time()), "icon": icon, "display": display}
            if account:
                pin["maker"] = maker_key(account, self.m.email_key)   # which moderator: a hash, never the address
            page = self._tidy(dict(page, pins=pins + [pin]), game)
            self._save(world, page)
            synced = self._tell_agent(world, page, created)
        out = self._view(role, world, created, game, live, page, cfg)
        return 200, {"message": "Saved." + ("" if synced else self.LATER),
                     "waypoint": next(w for w in out["waypoints"] if w["id"] == wid), **out}

    LATER = " The game hears about it within a few minutes."
    LOOKS = "Pick one of the icons, and Normal or Prominent."

    def _height(self, world, dim, x, z):
        """The y of the top block there, from the heights drawn with the map; None if there is
        none (the Nether, nothing drawn yet, or the bucket didn't answer: a pin is still a pin)."""
        try:
            return _int(self.m.map_height(world, dim, x, z), MIN_Y, MAX_Y)
        except self.m.ComputeError as exc:
            self.m.log_event("warn", f"waypoints: height: {exc}")
            return None

    def height(self, role, args):
        """GET /api/map/height?dim=&x=&z=[&world=]: what y a pin dropped there would get. For
        those who may drop one: the form shows it before the pin is saved."""
        no = self.m.denied(role, "waypoints.add", "drop pins on the map")
        if no:
            return no
        try:
            x, z = (int(v) if isinstance(v, str) and re.fullmatch(r"-?[0-9]{1,8}", v) else None for v in (args.get("x"), args.get("z")))
        except ValueError:
            x = z = None
        place = clean_place(args.get("dim"), x, None, z, need_y=False)
        if not place:
            return 400, {"error": "Bad request."}
        where = self._where(role, args.get("world"))
        if len(where) == 2:
            return where
        return 200, {"world": where[3], "y": self._height(where[3], place[0], x, z)}

    def edit(self, role, body):
        """POST /api/map/waypoints/edit: the name, the icon and the display of any waypoint (any
        of the three; what isn't sent stays). A pin is the page's own; for a game waypoint the
        change is kept here, shown at once, and handed to the agent, which writes it into the
        game's list. A new name follows the rules of every name, and can't be one its maker
        (the player, or for a pin the role) already uses for another."""
        no = self._begin(role, "waypoints.edit", "change waypoints on the map", body)
        if no:
            return no
        wid, icon, display, typed = body.get("id"), body.get("icon"), body.get("display"), body.get("name")
        if not isinstance(wid, str) or not ID_RE.fullmatch(wid):
            return 400, {"error": "Bad request."}
        if ((icon is None and display is None and typed is None) or not (icon is None or (isinstance(icon, str) and icon in ICONS))
                or not (display is None or (isinstance(display, str) and display in DISPLAYS))):
            return 400, {"error": self.LOOKS}
        name = clean_name(typed) if typed is not None else None
        if typed is not None and not name:
            return 400, {"error": NAME_RULES}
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
            pins, edits = since(page["pins"], created), dict(page["edits"])
            if wid[0] == "p":
                old = next((p for p in pins if p["id"] == wid), None)
                if not old:
                    return 404, {"error": "That waypoint is gone."}
                if name and name.lower() != old["name"].lower() and any(
                        p is not old and p["role"] == old["role"] and p["name"].lower() == name.lower() for p in pins):
                    return 409, {"error": "There is already a pin called that."}
                new = dict(old, name=name or old["name"], icon=icon or old["icon"], display=display or old["display"])
                pins = [new if p is old else p for p in pins]
                same = new == old
            else:
                rows = since(game["list"], created) if game else []
                row = next((w for w in rows if w["id"] == wid), None)
                if not row or wid in page["gone"]:
                    return 404, {"error": "That waypoint is gone."}
                was, was_called = looks(row, page), called(row, page)
                if name and name.lower() != was_called[0].lower() and any(
                        w is not row and w["by"].lower() == row["by"].lower() and w["id"] not in page["gone"]
                        and called(w, page)[0].lower() == name.lower() for w in rows):
                    return 409, {"error": f"{row['by']} already has a waypoint called that."}
                now = (icon or was[0], display or was[1])
                # A rename still on its way stays with an icon change made after it.
                new_name = name if name and (name, 0) != was_called else renamed(row, page)
                same = now == was and new_name == renamed(row, page)
                # Later than the last change either side knows of: the agent takes only a newer one.
                stamp = max(int(time.time()), row["edited"] + 1, (edits.get(wid) or [0, 0, 0])[2] + 1)
                edits[wid] = [now[0], now[1], stamp] + ([new_name] if new_name else [])
            if same:
                return 200, {"message": "No change.", **self._view(role, world, created, game, live, page, cfg)}
            page = self._tidy(dict(page, pins=pins, edits=edits), game, keep=wid)
            self._save(world, page)
            synced = self._tell_agent(world, page, created)
        return 200, {"message": ("Renamed." if name and not icon and not display else "Changed.")
                     + ("" if synced or wid[0] == "p" else self.LATER),
                     **self._view(role, world, created, game, live, page, cfg)}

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
            page = self._tidy(dict(page, pins=pins, gone=gone), game, keep=wid)
            self._save(world, page)
            synced = self._tell_agent(world, page, created)
        return 200, {"message": "Removed." + ("" if synced else self.LATER),
                     **self._view(role, world, created, game, live, page, cfg)}

    def _tidy(self, page, game, keep=None):
        """Forget what the agent has carried out: removals its newer list no longer has, and
        changes it has written into the row (or whose waypoint is gone)."""
        gone, edits = page["gone"], {g: e for g, e in page["edits"].items() if g not in page["gone"]}
        if game and game["at"] <= time.time() + CLOCK_SKEW:
            have = {w["id"]: w for w in game["list"]}
            gone = {g: t for g, t in gone.items() if g == keep or g in have or game["at"] <= t + 5}
            edits = {g: e for g, e in edits.items()
                     if g not in gone and (pending(e, have[g]) if g in have else g == keep or game["at"] <= e[2] + 5)}
        if len(gone) > self.per_world:   # can't happen while the game list is capped; bounded anyway
            gone = dict(sorted(gone.items(), key=lambda kv: kv[1])[-self.per_world:])
        if len(edits) > self.per_world:
            edits = dict(sorted(edits.items(), key=lambda kv: kv[1][2])[-self.per_world:])
        return {"pins": page["pins"], "gone": gone, "edits": edits}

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
                want = {w: _same(e) for w, e in want.items() if e["gone"] or e["pins"] or e["set"]}
                if want == {w: _same(e) for w, e in now.items()}:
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
