"""Server settings > Map: the map's settings, kept in the settings record (settings.json).

Per world: "map_spoilers" (Allow spoilers on the map), off for a new, adopted or migrated world.
For every world: "positions_to_friends" (Show player positions to friends); the Terraform value
only fills it in until the owner has set it. Only the owner changes either (tests/test_roles.py has
the rows for moderator and friend). A write made from settings that have changed is a 409 and
changes nothing. The map itself shows no setting, lock or hint. Turning spoilers on draws nothing
new for a viewer; what it lets out (the seed, by one endpoint) is in tests/test_mapseed.py. Tests never call real GCP."""

import json
import os
import re
import shutil
import subprocess
import unittest

from helpers import MOD_EMAIL, OWNER_EMAIL, ROOT, FakeCompute, FakeGCS, FakeRequest, id_token, load_main

KEY = "friend-token"
BUCKET = "mc-state-test"
STATIC = os.path.join(ROOT, "functions", "static")
W = {"seed": "", "mode": "survival", "difficulty": "hard", "level_type": "normal", "hardcore": False, "created": 0}
SAVED = {"v": 1, "rev": 7, "world": "castle",
         "worlds": {"world": W, "castle": dict(W, title="Castle", created=1700000000)},
         "players": [{"name": "OwnerName", "op": True}, {"name": "Friend_1", "op": False}], "delete": []}
EMAILS = {"owner": OWNER_EMAIL, "moderator": MOD_EMAIL, "friend": None}
NODE = shutil.which("node")


def read(name):
    with open(os.path.join(STATIC, name), encoding="utf-8") as f:
        return f.read()


def js(expr):
    out = subprocess.run([NODE, "-e", read("tools.js") + "\nconsole.log(JSON.stringify(" + expr + "))"],
                         capture_output=True, text=True, timeout=30, check=True).stdout
    return json.loads(out)


class Base(unittest.TestCase):
    """With a state bucket (the record is settings.json) or, bucket=False, without one (mc-config is the record)."""
    bucket = True
    more = {}

    def setUp(self):
        self.load()

    def load(self, **more):
        env = {"MODERATOR_EMAILS": MOD_EMAIL, **({"STATE_BUCKET": BUCKET} if self.bucket else {}), **self.more, **more}
        for k in ("SHOW_POSITIONS_TO_FRIENDS", "SHOW_ONLINE_NAMES_TO_FRIENDS", "STATE_BUCKET"):
            os.environ.pop(k, None)
        self.main = load_main(**env)
        self.main.ping_cached = lambda host, port: None
        self.api = FakeCompute(self.main)
        self.main._api = self.api
        self.gcs = FakeGCS(BUCKET)
        self.main._gcs_request = self.gcs
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in env])
        self.save(SAVED)

    def save(self, cfg):
        """Put these settings where the record is."""
        if self.bucket:
            self.gcs.put("settings.json", cfg)
            self.main._settings.forget()
        items = [i for i in self.api.inst["metadata"]["items"] if i["key"] != "mc-config"]
        self.api.inst["metadata"] = {"fingerprint": "f", "items": items + [{"key": "mc-config", "value": json.dumps(cfg)}]}

    def record(self):
        if self.bucket:
            return self.gcs.live("settings.json")
        doc = json.loads({i["key"]: i["value"] for i in self.api.inst["metadata"]["items"]}["mc-config"])
        return {k: v for k, v in doc.items() if k != "gen"}

    def call(self, method, path, body=None, role="owner"):
        email = EMAILS[role]
        out, code, _ = self.main.page(FakeRequest(method, path, KEY, body, gtoken=id_token(email=email) if email else None))
        return code, json.loads(out)

    def status(self, role="owner"):
        return self.call("GET", "/api/status", role=role)[1]

    def world(self, st, name):
        return next(w for w in st["worlds"] if w["name"] == name)


class Spoilers(Base):
    @staticmethod
    def same(st):
        """A status without what moves by itself (the clock, the settings' revision, the order of the list of worlds)."""
        st = {k: v for k, v in st.items() if k not in ("now", "rev")}
        if isinstance(st.get("worlds"), list):
            st["worlds"] = sorted(st["worlds"], key=lambda w: w["name"])
        return st

    def test_every_world_starts_off(self):
        st = self.status()
        self.assertEqual([(w["name"], w["map_spoilers"]) for w in st["worlds"]], [("world", False), ("castle", False)])
        # Off is no key at all: a world that was there before this setting (migrated) is off.
        for w in self.record()["worlds"].values():
            self.assertNotIn("map_spoilers", w)
        # clean_world: only true is on; anything else is dropped, never an error.
        for value in (False, None, 1, "true", "yes", [True], {"on": True}):
            self.assertEqual(self.main.clean_world(dict(W, map_spoilers=value)), W, value)
        self.assertEqual(self.main.clean_world(dict(W, map_spoilers=True)), dict(W, map_spoilers=True))

    def test_a_new_world_starts_off_whatever_is_sent(self):
        self.main.world_report = lambda *a, **k: None
        code, st = self.call("POST", "/api/world/create", {"name": "brand-new", "seed": "", "mode": "survival", "difficulty": "normal",
                                                             "level_type": "normal", "hardcore": False, "map_spoilers": True})
        self.assertEqual(code, 200, st)
        made = [w for n, w in self.record()["worlds"].items() if n not in SAVED["worlds"]]
        self.assertEqual(len(made), 1)
        self.assertNotIn("map_spoilers", made[0])
        self.assertTrue(all(w["map_spoilers"] is False for w in st["worlds"]))

    def test_the_owner_turns_it_on_and_off_for_one_world(self):
        code, st = self.call("POST", "/api/world/spoilers", {"name": "castle", "on": True})
        self.assertEqual((code, st["message"]), (200, "Spoilers allowed for Castle."))
        self.assertIs(self.world(st, "castle")["map_spoilers"], True)
        self.assertIs(self.world(st, "world")["map_spoilers"], False)            # each world has its own
        rec = self.record()
        self.assertEqual((rec["rev"], rec["worlds"]["castle"]["map_spoilers"]), (8, True))
        self.assertNotIn("map_spoilers", rec["worlds"]["world"])
        self.assertEqual(rec["worlds"]["castle"]["title"], "Castle")              # nothing else of the world moved
        # Again: no change, nothing written.
        code, st = self.call("POST", "/api/world/spoilers", {"name": "castle", "on": True})
        self.assertEqual((code, st["message"], self.record()["rev"]), (200, "No change.", 8))
        code, st = self.call("POST", "/api/world/spoilers", {"name": "castle", "on": False})
        self.assertEqual((code, st["message"]), (200, "Spoilers off for Castle."))
        self.assertNotIn("map_spoilers", self.record()["worlds"]["castle"])
        self.assertEqual(self.record()["rev"], 9)

    def test_switching_worlds_brings_that_worlds_own_value(self):
        self.call("POST", "/api/world/spoilers", {"name": "world", "on": True})
        st = self.status()
        self.assertEqual((st["world"], self.world(st, st["world"])["map_spoilers"]), ("castle", False))
        code, st = self.call("POST", "/api/world/switch", {"name": "world"})
        self.assertEqual(code, 200, st)
        st = self.status()
        self.assertEqual((st["world"], self.world(st, st["world"])["map_spoilers"]), ("world", True))
        self.assertIs(self.world(st, "castle")["map_spoilers"], False)
        # Renaming a world or changing its presets leaves the setting where it is.
        self.call("POST", "/api/world/rename", {"name": "world", "title": "Old World"})
        self.call("POST", "/api/world/presets", {"name": "world", "presets": [["cabin", "home", "normal", "cabin"]]})
        self.assertIs(self.record()["worlds"]["world"]["map_spoilers"], True)

    def test_a_rename_and_new_presets_keep_the_setting(self):
        """Both write the whole world back: an allowed world stays allowed, and one that is off gains no key."""
        self.assertEqual(self.call("POST", "/api/world/spoilers", {"name": "castle", "on": True})[0], 200)
        for name, title in (("castle", "Keep"), ("world", "Old World")):
            code, st = self.call("POST", "/api/world/rename", {"name": name, "title": title})
            self.assertEqual(code, 200, st)
            code, st = self.call("POST", "/api/world/presets", {"name": name, "presets": [["cabin", "home", "normal", "cabin"]]})
            self.assertEqual(code, 200, st)
        rec = self.record()["worlds"]
        self.assertEqual((rec["castle"]["title"], rec["world"]["title"]), ("Keep", "Old World"))      # (they did change something)
        self.assertEqual(len(rec["castle"]["presets"]), 1)
        self.assertIs(rec["castle"]["map_spoilers"], True)
        self.assertNotIn("map_spoilers", rec["world"])
        st = self.status()
        self.assertEqual((self.world(st, "castle")["map_spoilers"], self.world(st, "world")["map_spoilers"]), (True, False))

    def test_what_is_refused(self):
        for body, code in (({"name": "castle"}, 400), ({"name": "castle", "on": "true"}, 400), ({"name": "castle", "on": 1}, 400),
                           ({"name": "../x", "on": True}, 400), ({"on": True}, 400), ({"name": "nowhere", "on": True}, 404)):
            self.assertEqual(self.call("POST", "/api/world/spoilers", body)[0], code, body)
        self.assertEqual(self.record(), SAVED)

    def test_only_the_owner(self):
        for role in ("moderator", "friend"):
            for path, body, what in (("/api/world/spoilers", {"name": "castle", "on": True}, "change a world's map settings"),
                                     ("/api/map/positions", {"on": True}, "change the map's settings")):
                code, out = self.call("POST", path, body, role)
                self.assertEqual((code, out["error"]), (403, f"Only the owner can {what}."), (role, path))
            st = self.status(role)
            self.assertNotIn("friends_positions", st)
            self.assertNotIn("map_spoilers", json.dumps(st))                    # nobody else is told a world's setting
            self.assertFalse({"map.spoilers.set", "map.positions.set"} & set(st["can"]))
        self.assertEqual(self.record(), SAVED)
        self.assertEqual((self.main.PERMS["map.spoilers.set"], self.main.PERMS["map.positions.set"]), (("owner",), ("owner",)))

    def test_it_changes_nothing_a_viewer_gets(self):
        before = {role: self.status(role) for role in EMAILS}
        self.call("POST", "/api/world/spoilers", {"name": "castle", "on": True})
        for role in ("moderator", "friend"):
            after = self.status(role)
            self.assertEqual(self.same(after), self.same(before[role]), role)
        # The write itself reads no seed (all it does with one is delete the file when switched off),
        # and the map's own rules know nothing of the setting. tests/test_mapseed.py has the seed's one way out.
        src = open(os.path.join(ROOT, "functions", "main.py"), encoding="utf-8").read()
        fn = src.split("def world_spoilers(role, body):")[1].split("\ndef ")[0]
        code = re.sub(r'"""(?:.|\n)*?"""', "", fn)
        self.assertEqual(re.findall(r"\w*seed\w*", code), ["forget_seed", "forget_seed"])
        self.assertNotIn("level.dat", code)
        self.assertNotIn("map_spoilers", open(os.path.join(ROOT, "functions", "maps.py"), encoding="utf-8").read())
        # clean_world (2), the owner's list of worlds (2), the write (2), map_seed's check (1), map_details' sweep (1)
        # and its "predicted" (1)
        self.assertEqual(len(re.findall(r'"map_spoilers"', src)), 9)


class Positions(Base):
    def friend(self):
        st = self.status("friend")
        return "positions" in st, "map.positions" in st["can"]

    def test_terraform_fills_it_in_until_the_owner_sets_it(self):
        self.assertEqual(self.status()["friends_positions"], {"on": False, "names": True})
        self.assertEqual(self.friend(), (False, False))
        self.load(SHOW_POSITIONS_TO_FRIENDS="true")
        self.assertEqual(self.status()["friends_positions"], {"on": True, "names": True})
        self.assertEqual(self.friend(), (True, True))
        self.assertNotIn("positions_to_friends", self.record())                   # reading saves nothing

    def test_once_saved_the_saved_value_is_the_only_one_used(self):
        self.load(SHOW_POSITIONS_TO_FRIENDS="true")
        code, st = self.call("POST", "/api/map/positions", {"on": False})
        self.assertEqual((code, st["message"], st["friends_positions"]), (200, "Saved.", {"on": False, "names": True}))
        self.assertIs(self.record()["positions_to_friends"], False)
        self.assertEqual(self.record()["rev"], 8)
        self.assertEqual(self.friend(), (False, False))
        saved = self.record()
        # Terraform says true, the owner said no: no. And the other way round.
        self.load(SHOW_POSITIONS_TO_FRIENDS="true"); self.save(saved)
        self.assertEqual(self.friend(), (False, False))
        self.load(SHOW_POSITIONS_TO_FRIENDS="false"); self.save(dict(saved, positions_to_friends=True))
        self.assertEqual(self.friend(), (True, True))
        self.assertEqual(self.status()["friends_positions"], {"on": True, "names": True})

    def test_saying_what_terraform_says_saves_it_too(self):
        code, st = self.call("POST", "/api/map/positions", {"on": False})
        self.assertEqual(code, 200, st)
        self.assertIs(self.record()["positions_to_friends"], False)                # now the owner's choice, not Terraform's
        code, st = self.call("POST", "/api/map/positions", {"on": False})
        self.assertEqual((st["message"], self.record()["rev"]), ("No change.", 8))

    def test_other_changes_keep_it(self):
        self.call("POST", "/api/map/positions", {"on": True})
        self.call("POST", "/api/players", {"action": "add", "name": "Someone"})
        self.call("POST", "/api/world/spoilers", {"name": "castle", "on": True})
        rec = self.record()
        self.assertEqual((rec["positions_to_friends"], rec["rev"]), (True, 10))
        self.assertEqual(self.friend(), (True, True))

    def test_it_still_needs_names_shown_to_friends(self):
        self.load(SHOW_ONLINE_NAMES_TO_FRIENDS="false")
        code, st = self.call("POST", "/api/map/positions", {"on": True})
        self.assertEqual(code, 200, st)
        self.assertEqual(st["friends_positions"], {"on": True, "names": False})    # the switch is kept, and the page says why it does nothing
        self.assertEqual(self.friend(), (False, False))
        for role in ("moderator", "owner"):
            self.assertIn("map.positions", self.status(role)["can"])               # the staff always see players

    def test_only_a_plain_true_or_false(self):
        for on in (None, "true", 1, 0, [], {}):
            self.assertEqual(self.call("POST", "/api/map/positions", {"on": on})[0], 400, on)
        self.assertEqual(self.call("POST", "/api/map/positions", {})[0], 400)
        self.assertEqual(self.record(), SAVED)
        # A saved value that is not a boolean is not a value: Terraform's stands.
        for junk in ("true", 1, None, []):
            self.assertNotIn("positions_to_friends", self.main.effective_config(json.dumps(dict(SAVED, positions_to_friends=junk)),
                                                                                {"world": "world", "difficulty": "normal", "players": []}))


class StaleWrites(Base):
    """The record changed after this page read it: 409, and nothing is changed."""

    def test_both_writes(self):
        for path, body in (("/api/world/spoilers", {"name": "castle", "on": True}), ("/api/map/positions", {"on": True})):
            self.load()
            self.status()                                                       # the page has read (and cached) rev 7
            theirs = dict(SAVED, players=SAVED["players"] + [{"name": "Theirs", "op": False}])
            self.gcs.put("settings.json", theirs)                               # same rev, new generation
            sets = self.api.count("/setMetadata") if hasattr(self.api, "count") else None
            code, out = self.call("POST", path, body)
            self.assertEqual(code, 409, (path, out))
            self.assertIn("changed somewhere else", out["error"])
            self.assertEqual(self.record(), theirs, path)                       # theirs stands
            if sets is not None:
                self.assertEqual(self.api.count("/setMetadata"), sets, path)   # and nothing reached the VM's copy
            code, out = self.call("POST", path, body)                           # trying again works, on top of theirs
            self.assertEqual(code, 200, out)
            self.assertIn({"name": "Theirs", "op": False}, self.record()["players"])


class WithoutABucket(Spoilers):
    """STATE_BUCKET unset: mc-config in the VM's metadata is the record, as before the state bucket."""
    bucket = False


class PositionsWithoutABucket(Positions):
    bucket = False


class Page(unittest.TestCase):
    def setUp(self):
        self.html, self.app, self.css = read("index.html"), read("app.js"), read("app.css")
        self.pane = self.html[self.html.index('<div class="pane" id="pane-map">'):self.html.index('<div class="pane" id="pane-create">')]

    def test_a_tab_only_the_owner_gets(self):
        self.assertIn('<button class="btn" role="tab" aria-selected="false" tabindex="-1" data-tab="map" data-can="map.spoilers.set">MAP</button>', self.html)
        self.assertIn("[data-can]:not(.can) { display: none !important; }", self.css)
        self.assertIn('if (!st || !can("map.spoilers.set")) return;', self.app)

    def test_two_titled_groups_a_switch_and_one_line_under_each(self):
        order = ['<h3 class="set-h">THIS WORLD</h3>', '<select class="inp" id="msWorld">', 'id="msSpoil" type="button" role="switch" aria-checked="false" aria-describedby="msSpoilSay"',
                 '<p class="small set-say" id="msSpoilSay"></p>', 'id="msAsk"', 'id="preBtn"', '<h3 class="set-h">ALL WORLDS', 'id="msHelp"', 'id="msTip"',
                 'id="msPos" type="button" role="switch" aria-checked="false" aria-describedby="msPosSay"', '<p class="small set-say" id="msPosSay"></p>']
        at = [self.pane.index(part) for part in order]
        self.assertEqual(at, sorted(at))
        self.assertIn("<span>ALLOW SPOILERS ON THE MAP</span><b>OFF</b>", self.pane)
        self.assertIn("<span>SHOW PLAYER POSITIONS TO FRIENDS</span><b>OFF</b>", self.pane)
        self.assertEqual(self.pane.count('role="switch"'), 2)                    # and no third setting: the live map is for everyone
        self.assertNotRegex(self.pane, r"(?i)live map|friends_live")
        self.assertIn('setAttr(btn, "aria-checked", on ? "true" : "false"); setText(btn.querySelector("b"), on ? "ON" : "OFF");', self.app)
        # The "?" says who the second switch is about.
        self.assertIn('aria-expanded="false" aria-controls="msTip" aria-label="Who this switch applies to">?</button>', self.pane)
        self.assertIn('<p class="small set-tip hide" id="msTip">This is about friends only. The owner and moderators always see players. It also needs names shown to friends.</p>', self.pane)
        self.assertNotRegex(self.pane, r"(?i)\son\w+=|javascript:|<script|style=")

    def test_turning_spoilers_on_asks_first(self):
        self.assertIn("<b id=\"msAskTitle\">Give everyone this world's seed?</b>", self.pane)
        self.assertIn('anyone who has the link can get the seed of <b id="msAskName"></b> and keeps it for good. Switching it off later only stops new requests.', self.pane)
        self.assertIn('<button class="btn warn" id="msAskYes" type="button">ALLOW SPOILERS</button><button class="btn" id="msAskNo" type="button">CANCEL</button>', self.pane)
        click = self.app[self.app.index('$("msSpoil").onclick'):self.app.index('$("msAskYes").onclick')]
        # Off is sent at once; on only opens the question.
        self.assertIn('if (w.map_spoilers) { msSend("/api/world/spoilers", { name: w.name, on: false }, $("msSpoil")); return; }', click)
        self.assertEqual(click.count("msSend("), 1)
        self.assertIn('$("msAskYes").onclick = () => { const w = msWorld(); $("msAsk").classList.remove("on"); if (w) msSend("/api/world/spoilers", { name: w.name, on: true }, $("msSpoil")); };', self.app)
        self.assertEqual(self.app.count('"/api/world/spoilers"'), 2)
        self.assertEqual(self.app.count('"/api/map/positions"'), 1)

    def test_the_world_dropdown(self):
        # Worlds of the settings (not a folder only found on disk); the current one first chosen and marked.
        self.assertIn("function msWorlds() { return ((st && st.worlds) || []).filter((w) => !w.found_on_disk); }", self.app)
        self.assertIn("return l.find((w) => w.name === msPick) || l.find((w) => w.name === st.world) || l[0] || null;", self.app)
        self.assertIn('const said = list.map((x) => worldTitle(st, x.name) + (x.name === st.world ? " (current)" : ""));', self.app)
        block = self.app[self.app.index("// ---------------------------------------------------------------- Server settings > Map"):self.app.index("// Waypoint presets (owner)")]
        for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "localStorage", "sessionStorage"):
            self.assertNotIn(banned, block)

    def test_the_presets_editor_is_a_panel_of_this_tab(self):
        self.assertIn('<form class="warnbox calm" id="preBox" novalidate data-can="waypoints.presets.set">', self.pane)
        self.assertEqual(self.html.count('id="preBtn"'), 1)
        worlds = self.html[self.html.index('<div class="pane on" id="pane-worlds">'):self.html.index('<div class="pane" id="pane-map">')]
        self.assertNotIn("PRESETS", worlds)
        self.assertIn('setCls($("msMain"), "hide", $("preBox").classList.contains("on"));', self.app)
        self.assertIn('setText($("preBtn"), "WAYPOINT PRESETS" + (n < 0 ? "" : " (" + n + ")") + "...");', self.app)

    @unittest.skipUnless(NODE, "node is not installed")
    def test_the_lines(self):
        self.assertEqual(js("[mapSpoilSay(false), mapPosSay(true, true), mapPosSay(false, true)]"),
                         ["The map shows only what players have explored.", "Friends see where online players are.", "Friends see no players on the map."])
        # On: once the server has read the seed, the map offers predictions and the seed can be had.
        self.assertEqual(js('[mapSpoilSay(true), mapSpoilSay(true, ""), mapSpoilSay(true, "no"), mapSpoilSay(true, "yes"), mapSpoilSay(false, "yes")]'),
                         ["Allowed.", "Allowed.", "Allowed. Predictions appear after the next map update.",
                          "Allowed. Everyone with the link has a Predicted group on the map, and can get this world's seed.",
                          "The map shows only what players have explored."])
        self.assertEqual(js("[mapPosSay(true, false), mapPosSay(false, false)]"),
                         ["Friends are not shown who is online (show_online_names_to_friends is off), so they see no players on the map even with this on.",
                          "Friends are not shown who is online (show_online_names_to_friends is off), so they see no players on the map."])

    def test_the_map_shows_no_setting_lock_or_hint(self):
        screen = self.html[self.html.index('id="mapScreen"'):]
        screen = screen[:screen.index("</section>")]
        # (Comments aside: they say when the Predicted group exists. Nothing a visitor reads, and no name in the code.)
        bare = lambda src: "\n".join(l for l in (re.sub(r"\s//\s.*$", "", l) for l in src.splitlines()) if not l.lstrip().startswith("//"))
        for name, src in (("the map screen", screen), ("map.js", bare(read("map.js"))), ("maptools.js", bare(read("maptools.js"))), ("mapview.js", read("mapview.js")),
                          ("mappred.js", bare(read("mappred.js")))):
            self.assertNotRegex(src, r"(?i)spoiler|map_spoilers|friends_positions|positions_to_friends|map\.spoilers|map\.positions\.set|msSpoil|msPos|locked", name)


if __name__ == "__main__":
    unittest.main()
