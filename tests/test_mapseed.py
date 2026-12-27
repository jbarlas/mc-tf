"""The seed's one way out: GET /api/map/seed, and how a seed gets to it.

The VM reads a world's seed only while the settings say the owner allows spoilers for that world
(mc-agent passes --seed to mc-map, and uploads seed.json), and the page gives it out only while
the same setting is on, read on every request. Switched off, the file is deleted from the bucket
at once. The seed is in no other answer. tests/test_map.py and tests/test_map_hostile.py have the
renderer's side (what is read from the save, and what a hostile save can do: nothing).
Tests never call real GCP."""

import json
import os
import re
import threading
import time
import unittest
from unittest import mock

from helpers import ROOT, FakeRequest, id_token
from test_agent_map import FakeProc, FakeStorage, MapCase, write
from test_mapsettings import BUCKET, EMAILS, KEY, SAVED, Base

EXPORTS = "mc-exports-test"
SA = "page@test-project.iam.gserviceaccount.com"
SEED = "-4172144997902289642"
OTHER = "7689156865098473341"
ROLES = ("owner", "moderator", "friend")
NOT_FOUND = {"error": "Not found."}


def seed_doc(world="castle", seed=SEED, version="26.4.1", **more):
    return json.dumps({"v": 1, "world": world, "seed": seed, "version": version, **more}).encode()


def allowed(*worlds):
    """SAVED with spoilers allowed for these worlds."""
    cfg = json.loads(json.dumps(SAVED))
    for w in worlds:
        cfg["worlds"][w]["map_spoilers"] = True
    return cfg


class SeedBase(Base):
    more = {"EXPORT_BUCKET": EXPORTS, "PAGE_SA": SA}

    def load(self, **more):
        super().load(**more)
        main = self.main
        self.exports = {"maptiles/castle/seed.json": seed_doc(), "maptiles/world/seed.json": seed_doc("world", OTHER)}
        self.reads, self.deleted, self.delete_fails = [], [], False

        def gcs_bytes(name, limit):
            self.reads.append(name)
            data = self.exports.get(name)
            return data if data is not None and len(data) <= limit else None

        def gcs_delete(name):
            self.deleted.append(name)
            if self.delete_fails:
                raise main.ComputeError("DELETE map object: HTTP 503")
            self.exports.pop(name, None)
        main._gcs_bytes, main._gcs_delete = gcs_bytes, gcs_delete
        main._authed = lambda: self.fail("the map went to the network")
        main._map_fetches.clear()
        main._seed_swept.clear()
        self.events = []
        main.log_event = lambda level, text: self.events.append((level, text))

    def seed(self, role="friend"):
        return self.call("GET", "/api/map/seed", role=role)

    def raw(self, method="GET", path="/api/map/seed", role="friend", key=KEY):
        email = EMAILS[role]
        return self.main.page(FakeRequest(method, path, key, None, gtoken=id_token(email=email) if email else None))


class SeedEndpoint(SeedBase):
    def test_off_is_a_404_for_everyone_and_the_bucket_is_not_even_read(self):
        for role in ROLES:
            code, out = self.seed(role)
            self.assertEqual((code, out["error"]), (404, "Not found."), role)
            self.assertNotIn(SEED, json.dumps(out))
        self.assertEqual(self.reads, [])                       # the setting is looked at first

    def test_on_gives_everyone_the_same_seed_and_version(self):
        self.save(allowed("castle"))
        got = {}
        for role in ROLES:
            code, out = self.seed(role)
            self.assertEqual(code, 200, role)
            got[role] = {k: v for k, v in out.items() if k != "signin"}
        self.assertEqual(got, {r: {"seed": SEED, "version": "26.4.1"} for r in ROLES})
        self.assertIsInstance(got["friend"]["seed"], str)      # text: a browser's numbers stop at 2^53
        self.assertEqual(set(self.reads), {"maptiles/castle/seed.json"})

    def test_the_answer_is_never_stored(self):
        self.save(allowed("castle"))
        body, code, headers = self.raw()
        self.assertEqual(code, 200)
        self.assertEqual(headers["Cache-Control"], "private, no-store")
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        body, code, headers = self.raw()                       # asked again: read again, nothing kept here
        self.assertEqual(self.reads, ["maptiles/castle/seed.json"] * 2)
        self.assertNotIn(SEED, repr([v for k, v in vars(self.main).items() if k.startswith("_map") or k.startswith("_seed")]))

    def test_on_but_nothing_uploaded_yet_is_a_404(self):
        self.save(allowed("castle"))
        del self.exports["maptiles/castle/seed.json"]
        for role in ROLES:
            self.assertEqual(self.seed(role)[0], 404, role)

    def test_another_worlds_seed_is_never_returned(self):
        # The other world allows spoilers, the current one does not: nothing.
        self.save(allowed("world"))
        for role in ROLES:
            code, out = self.seed(role)
            self.assertEqual(code, 404, role)
            self.assertNotIn(OTHER, json.dumps(out))
        self.assertEqual(self.reads, [])
        # Both allow it: the current world's, never the other's.
        self.save(allowed("world", "castle"))
        self.assertEqual(self.seed()[1]["seed"], SEED)
        # The current world has no file: not the other world's instead.
        del self.exports["maptiles/castle/seed.json"]
        self.assertEqual(self.seed()[0], 404)
        self.assertNotIn("maptiles/world/seed.json", self.reads)
        # A file in this world's folder that says it is another world's: refused.
        self.exports["maptiles/castle/seed.json"] = seed_doc("world", OTHER)
        code, out = self.seed()
        self.assertEqual(code, 404)
        self.assertNotIn(OTHER, json.dumps(out))
        # No argument chooses a world.
        email = EMAILS["owner"]
        for args in ({"world": "world"}, {"name": "world"}, {"w": "world"}):
            out, code, _ = self.main.page(FakeRequest("GET", "/api/map/seed", KEY, None, args=args, gtoken=id_token(email=email)))
            self.assertEqual(code, 404, args)
            self.assertNotIn(OTHER, out)

    def test_switching_worlds_follows_the_world(self):
        self.save(allowed("world", "castle"))
        self.assertEqual(self.seed()[1]["seed"], SEED)
        self.save(dict(allowed("world", "castle"), world="world", rev=8))
        self.assertEqual(self.seed()[1]["seed"], OTHER)
        self.save(dict(allowed("castle"), world="world", rev=9))
        self.assertEqual(self.seed()[0], 404)

    def test_the_setting_is_read_on_every_request_not_from_a_copy(self):
        self.save(allowed("castle"))
        self.assertEqual(self.seed()[0], 200)
        self.status()                                          # (this instance now holds a copy of the settings)
        # Switched off somewhere else (another instance of the page): this one has not been told.
        off = dict(SAVED, rev=9)
        if self.bucket:
            self.gcs.put("settings.json", off)
        else:
            items = [i for i in self.api.inst["metadata"]["items"] if i["key"] != "mc-config"]
            self.api.inst["metadata"] = {"fingerprint": "g", "items": items + [{"key": "mc-config", "value": json.dumps(off)}]}
        before = len(self.reads)
        for role in ROLES:
            self.assertEqual(self.seed(role)[0], 404, role)
        self.assertEqual(len(self.reads), before)              # and the file (still there) was not read

    def test_no_key_is_the_same_404_as_an_unknown_route(self):
        self.save(allowed("castle"))
        unknown = self.raw(path="/api/no-such-thing")
        self.assertEqual((unknown[1], json.loads(unknown[0])), (404, NOT_FOUND))
        for key in (None, "", "wrong", KEY + "x"):
            for role in ROLES:
                self.assertEqual(self.raw(role=role, key=key), unknown, (key, role))
        self.assertEqual(self.reads, [])
        out, code, _ = self.raw(method="POST")
        self.assertNotEqual(code, 200)
        self.assertNotIn(SEED, out)

    def test_what_the_vm_uploaded_is_not_trusted(self):
        self.save(allowed("castle"))
        bad = {
            "not JSON": b"{", "nothing": b"", "a list": b"[1]", "text": b'"' + SEED.encode() + b'"',
            "a number, not text": json.dumps({"v": 1, "world": "castle", "seed": int(SEED), "version": "26.4.1"}).encode(),
            "past 64 bits": seed_doc(seed="9223372036854775808"), "below 64 bits": seed_doc(seed="-9223372036854775809"),
            "20 digits": seed_doc(seed="1" * 20), "a word": seed_doc(seed="glacier"), "empty": seed_doc(seed=""),
            "a space": seed_doc(seed=" 5"), "a plus": seed_doc(seed="+5"), "a zero in front": seed_doc(seed="05"),
            "minus zero": seed_doc(seed="-0"), "a fraction": seed_doc(seed="5.0"), "an exponent": seed_doc(seed="5e3"),
            "a line after": seed_doc(seed="5\n"), "markup": seed_doc(seed="<b>5</b>"),
            "another version of the file": json.dumps({"v": 2, "world": "castle", "seed": "5", "version": ""}).encode(),
            "no world": json.dumps({"v": 1, "seed": "5", "version": ""}).encode(),
            "too large": seed_doc(pad="x" * 5000),
            "nested deep": b"[" * 100000 + b"]" * 100000,
        }
        for why, raw in bad.items():
            self.exports["maptiles/castle/seed.json"] = raw
            code, out = self.seed()
            self.assertEqual((code, out["error"]), (404, "Not found."), why)
        for version in ("<script>", "26.4.1\n", "", "x" * 33, 26, None, ["26.4.1"], " 26", "a\u202eb"):
            self.exports["maptiles/castle/seed.json"] = json.dumps({"v": 1, "world": "castle", "seed": "5", "version": version}).encode()
            code, out = self.seed()
            self.assertEqual((code, out["seed"], out["version"]), (200, "5", ""), repr(version))
        for seed in ("0", "-1", "9223372036854775807", "-9223372036854775808", "9007199254740993"):
            self.exports["maptiles/castle/seed.json"] = seed_doc(seed=seed, extra="<b>", html="<script>")
            code, out = self.seed()
            self.assertEqual((code, sorted(out)), (200, ["seed", "signin", "version"]), seed)   # built here, nothing copied
            self.assertEqual(out["seed"], seed)

    def test_without_the_exports_bucket_there_is_no_seed(self):
        self.load(EXPORT_BUCKET="")
        self.save(allowed("castle"))
        self.assertEqual(self.seed()[0], 404)
        self.assertEqual(self.reads, [])

    def test_it_counts_as_a_read_of_the_bucket(self):
        self.save(allowed("castle"))
        self.main._map_fetches.extend([time.time()] * self.main.MAP_FETCHES_PER_MINUTE)
        code, out = self.seed()
        self.assertEqual((code, out["error"]), (429, "The map is busy. Try again in a moment."))
        self.assertEqual(self.reads, [])
        self.main._map_fetches.clear()
        self.assertEqual(self.seed()[0], 200)
        self.assertEqual(len(self.main._map_fetches), 1)

    def test_the_seed_is_in_no_other_answer(self):
        self.save(allowed("castle", "world"))
        self.exports["maptiles/castle/map.json"] = json.dumps(
            {"v": 1, "at": 5, "seed": SEED, "dims": {"over": {"at": 5, "seed": SEED, "tiles": {"0": {"0_0": 7}, "1": {}, "2": {}, "3": {}}}}}).encode()
        self.exports["maptiles/castle/markers.json"] = json.dumps({"v": 1, "at": 5, "seed": SEED, "spawn": {"x": 1, "y": 2, "z": 3, "seed": SEED}}).encode()
        for role in ROLES:
            for path in ("/api/status", "/api/map", "/api/map/waypoints"):
                body, code, headers = self.raw(path=path, role=role)
                for s in (SEED, OTHER):
                    self.assertNotIn(s, body, (role, path))
                    self.assertNotIn(s, json.dumps(headers), (role, path))
            self.assertEqual(json.loads(self.raw(path="/api/map", role=role)[0])["map"]["dims"]["over"]["tiles"]["0"], {"0_0": 7})
        # The only route with the word in it, and the only function that reads the file.
        self.assertEqual(sorted(p for _, p in self.main.ROUTES if "seed" in p), ["/api/map/seed"])
        with open(os.path.join(ROOT, "functions", "main.py"), encoding="utf-8") as f:
            src = f.read()
        # map_seed reads it and forget_seed deletes it; seed_version reads it too, and keeps only the game's version
        self.assertEqual(src.count("maps.seed_object("), 3)
        self.assertEqual(src.count("maps.clean_seed("), 2)
        told = src.split("def seed_version(world):")[1].split("\ndef ")[0]
        self.assertIn('version = seed["version"] if seed else None', told)
        self.assertIn("_seed_there[world] = (time.time(), version)", told)
        self.assertEqual(told.count("_seed_there[world] ="), 1)
        self.assertNotRegex(told.split('version = seed["version"] if seed else None')[1], r"\bseed\b(?!_)")       # after that line the seed is not named again
        self.assertIn("_gcs_bytes(maps.seed_object(world), maps.MAX_SEED_BYTES)", src.split("def map_seed(role):")[1].split("\ndef ")[0])
        self.assertIn("_gcs_delete(maps.seed_object(world))", src.split("def forget_seed(world):")[1].split("\ndef ")[0])


class SeedEndpointWithoutABucket(SeedEndpoint):
    """STATE_BUCKET unset: mc-config in metadata is the record, and the same rules hold."""
    bucket = False


class SeedRecordUnavailable(SeedBase):
    def test_if_the_record_cannot_be_read_the_answer_is_no(self):
        self.save(allowed("castle"))
        self.assertEqual(self.seed()[0], 200)
        self.gcs.fail = 503          # the copy in metadata still says "allowed": that is not enough
        before = len(self.reads)
        for role in ROLES:
            self.assertEqual(self.seed(role)[0], 404, role)
        self.assertEqual(len(self.reads), before)


class SwitchingOff(SeedBase):
    FILE = "maptiles/castle/seed.json"

    def test_off_deletes_the_file_at_once(self):
        self.save(allowed("castle"))
        self.assertEqual(self.seed()[0], 200)
        code, st = self.call("POST", "/api/world/spoilers", {"name": "castle", "on": False})
        self.assertEqual((code, st["message"]), (200, "Spoilers off for Castle."))
        self.assertEqual(self.deleted, [self.FILE])
        self.assertNotIn(self.FILE, self.exports)
        self.assertIn("maptiles/world/seed.json", self.exports)       # that world's, and no other's
        self.assertNotIn("map_spoilers", self.record()["worlds"]["castle"])
        for role in ROLES:
            self.assertEqual(self.seed(role)[0], 404, role)

    def test_the_setting_is_saved_before_the_file_goes(self):
        self.save(allowed("castle"))
        seen = []
        real = self.main._gcs_delete
        self.main._gcs_delete = lambda name: seen.append("map_spoilers" in self.record()["worlds"]["castle"]) or real(name)
        self.call("POST", "/api/world/spoilers", {"name": "castle", "on": False})
        self.assertEqual(seen, [False])                    # never a moment with the file gone and the setting on

    def test_off_when_it_was_off_already_still_clears_a_left_over(self):
        code, st = self.call("POST", "/api/world/spoilers", {"name": "castle", "on": False})
        self.assertEqual((code, st["message"]), (200, "No change."))
        self.assertEqual(self.deleted, [self.FILE])
        self.assertNotIn(self.FILE, self.exports)

    def test_on_deletes_nothing(self):
        code, st = self.call("POST", "/api/world/spoilers", {"name": "castle", "on": True})
        self.assertEqual(code, 200)
        self.assertEqual(self.deleted, [])
        self.assertEqual(self.seed()[1]["seed"], SEED)

    def test_a_delete_that_fails_does_not_bring_the_seed_back(self):
        self.save(allowed("castle"))
        self.delete_fails = True
        code, st = self.call("POST", "/api/world/spoilers", {"name": "castle", "on": False})
        self.assertEqual((code, st["message"]), (200, "Spoilers off for Castle."))
        self.assertNotIn("map_spoilers", self.record()["worlds"]["castle"])
        self.assertIn(self.FILE, self.exports)                         # still in the bucket ...
        for role in ROLES:
            self.assertEqual(self.seed(role)[0], 404, role)            # ... and not given to anyone
        self.assertIn(("error", "map: the seed file of the world castle could not be deleted: ComputeError"), self.events)
        self.assertNotIn(SEED, json.dumps(self.events))
        # The next look at the map tries again.
        self.delete_fails = False
        self.call("GET", "/api/map", role="friend")
        self.assertNotIn(self.FILE, self.exports)

    def test_a_file_that_arrives_after_off_is_swept_when_the_map_is_looked_at(self):
        # The VM sent it just as spoilers were being switched off.
        self.assertIn(self.FILE, self.exports)
        self.call("GET", "/api/map", role="friend")
        self.assertEqual(self.deleted, [self.FILE])
        self.exports[self.FILE] = seed_doc()
        for _ in range(5):
            self.call("GET", "/api/map", role="friend")
        self.assertEqual(self.deleted, [self.FILE])                     # not at every look
        self.main._seed_swept[("castle")] -= self.main.SEED_SWEEP_SECONDS + 1
        self.call("GET", "/api/map", role="moderator")
        self.assertEqual(self.deleted, [self.FILE] * 2)
        self.assertNotIn(self.FILE, self.exports)

    def test_while_it_is_allowed_nothing_is_swept(self):
        self.save(allowed("castle"))
        for role in ROLES:
            self.call("GET", "/api/map", role=role)
        self.assertEqual(self.deleted, [])
        self.assertEqual(self.seed()[0], 200)

    def test_deleting_a_world_deletes_its_seed_file(self):
        self.save(allowed("world", "castle"))
        self.main.pre_backup = lambda *a, **k: ""
        code, st = self.call("POST", "/api/world/delete", {"name": "world", "confirm": "World"})
        self.assertEqual(code, 200, st)
        self.assertEqual(self.deleted, ["maptiles/world/seed.json"])
        self.assertIn(self.FILE, self.exports)

    def test_only_the_owner_switches_it(self):
        self.save(allowed("castle"))
        for role in ("moderator", "friend"):
            self.assertEqual(self.call("POST", "/api/world/spoilers", {"name": "castle", "on": False}, role)[0], 403)
        self.assertEqual(self.deleted, [])
        self.assertEqual(self.seed()[0], 200)


class SwitchingOffWithoutABucket(SwitchingOff):
    bucket = False


# ---- the VM's side: mc-agent ---------------------------------------------------------------

def cfg_for(a, world="world", on=True, current=None):
    w = {"seed": "", "mode": "survival", "difficulty": "normal", "level_type": "normal", "hardcore": False, "created": 0}
    raw = {"v": 1, "rev": 3, "world": current or world, "worlds": {world: dict(w, map_spoilers=on), "other": dict(w)},
           "players": [], "delete": []}
    return a.effective_config(json.dumps(raw), a.parse_defaults(None))


class AgentSetting(MapCase):
    def test_the_agent_keeps_the_flag_as_the_page_does(self):
        w = {"seed": "", "mode": "survival", "difficulty": "normal", "level_type": "normal", "hardcore": False, "created": 0}
        self.assertEqual(self.a.clean_world(dict(w, map_spoilers=True)), dict(w, map_spoilers=True))
        for value in (False, None, 1, "true", "on", [True], {"on": True}):
            self.assertEqual(self.a.clean_world(dict(w, map_spoilers=value)), w, value)
        self.assertEqual(self.a.clean_world(w), w)

    def test_only_the_running_world_and_only_while_the_settings_say_so(self):
        a = self.a
        self.assertEqual(a._seed, {"world": None})                   # nothing is allowed until the settings say so
        self.assertFalse(a.seed_allowed("world"))
        a.seed_sync(cfg_for(a), {"world": "world"})
        self.assertTrue(a.seed_allowed("world"))
        self.assertFalse(a.seed_allowed("other"))
        self.assertFalse(a.seed_allowed(None))
        a.seed_sync(cfg_for(a, on=False), {"world": "world"})
        self.assertFalse(a.seed_allowed("world"))
        # Another world's permission is not this one's.
        a.seed_sync(cfg_for(a), {"world": "other"})
        self.assertFalse(a.seed_allowed("other"))
        self.assertFalse(a.seed_allowed("world"))
        # No settings from the page (the defaults): no.
        a.seed_sync(a.effective_config(None, a.parse_defaults(None)), {"world": "world"})
        self.assertFalse(a.seed_allowed("world"))
        for odd in ({}, {"world": None}, {"world": "../x"}, {"world": 5}):
            a.seed_sync(cfg_for(a), odd)
            self.assertEqual(a._seed, {"world": None}, odd)

    def test_switched_off_the_file_is_taken_out_of_the_map_folder_at_the_next_look(self):
        a = self.a
        path = os.path.join(self.out, "seed.json")
        write(path, seed_doc("world"))
        a.seed_sync(cfg_for(a), {"world": "world"})
        self.assertTrue(os.path.exists(path))
        a.seed_sync(cfg_for(a, on=False), {"world": "world"})
        self.assertFalse(os.path.exists(path))
        a.seed_sync(cfg_for(a, on=False), {"world": "world"})        # nothing there: nothing to do, nothing said
        self.assertEqual(self.logs, [])
        # A link in its place is removed, not followed.
        target = os.path.join(self.tmp.name, "elsewhere")
        write(target, b"keep")
        os.symlink(target, path)
        a.seed_sync(cfg_for(a, on=False), {"world": "world"})
        self.assertFalse(os.path.lexists(path))
        self.assertTrue(os.path.exists(target))

    def test_the_settings_loop_looks_before_the_map_does(self):
        with open(os.path.join(ROOT, "scripts", "mc-agent.py"), encoding="utf-8") as f:
            src = f.read()
        loop = src.split("def do_run():")[1]
        self.assertIn("        cfg = load_cfg(attrs)\n        seed_sync(cfg, applied)\n        try:\n            if map_step(", loop)
        self.assertEqual(src.count("seed_sync("), 2)
        self.assertEqual(src.count('"--seed"'), 1)


class AgentDraw(MapCase):
    def setUp(self):
        super().setUp()
        write(os.path.join(self.a.DATA, "world", "level.dat"))
        self.popen = []
        self.a.map_image = lambda build=True: "mc-map:0123456789abcdef"

        class R:
            returncode, stdout, stderr = 0, "", ""
        self.a.run = lambda args, timeout=120: R()
        patch = mock.patch.object(self.a.subprocess, "Popen", lambda args, **kw: self.popen.append(args) or FakeProc())
        patch.start()
        self.addCleanup(patch.stop)
        self.stop = threading.Event()

    def tail(self):
        args = self.popen[-1]
        return args[args.index("render"):]

    def test_the_renderer_is_told_to_read_the_seed_only_while_it_is_allowed(self):
        a = self.a
        for live in (False, True):
            kw = {"live": True, "seconds": 45} if live else {}
            self.assertTrue(a.draw_map("world", self.out, self.stop, **kw))
            self.assertNotIn("--seed", self.popen[-1], live)
            a.seed_sync(cfg_for(a), {"world": "world"})
            self.assertTrue(a.draw_map("world", self.out, self.stop, **kw))
            self.assertEqual(self.popen[-1].count("--seed"), 1, live)
            self.assertEqual(self.tail()[:8], ["render", "--data", "/data", "--world", "world", "--out", "/out", "--seconds"])
            a.seed_sync(cfg_for(a, on=False), {"world": "world"})
            self.assertTrue(a.draw_map("world", self.out, self.stop, **kw))
            self.assertNotIn("--seed", self.popen[-1], live)

    def test_not_for_a_world_other_than_the_one_allowed(self):
        a = self.a
        write(os.path.join(a.DATA, "other", "level.dat"))
        a.seed_sync(cfg_for(a), {"world": "world"})
        self.assertTrue(a.draw_map("other", os.path.join(a.MAPS, "other"), self.stop))
        self.assertNotIn("--seed", self.popen[-1])


class AgentUpload(MapCase):
    KEY = "maptiles/world/seed.json"

    def setUp(self):
        super().setUp()
        self.tile("over/0/0_0.png", b"tile one")
        self.tile("markers.json", b'{"v":1}')
        self.tile("map.json", b'{"v":1,"dims":{}}')
        self.seed_path = os.path.join(self.out, "seed.json")
        write(self.seed_path, seed_doc("world"))
        self.stop = threading.Event()
        self.gcs = FakeStorage()
        self.map = ["maptiles/world/over/0/0_0.png", "maptiles/world/markers.json", "maptiles/world/map.json"]

    def allow(self, on=True):
        self.a.seed_sync(cfg_for(self.a, on=on), {"world": "world"})

    def upload(self, **kw):
        return self.a.upload_map("world", self.policy, self.out, self.stop, connect=self.gcs.connect, **kw)

    def test_not_allowed_it_is_not_uploaded_and_the_local_file_goes(self):
        self.assertTrue(self.upload())
        self.assertEqual(self.gcs.keys(), self.map)
        self.assertFalse(os.path.exists(self.seed_path))
        for r in self.gcs.requests:
            self.assertNotIn(SEED.encode(), r["body"])

    def test_allowed_it_goes_up_first_built_again_with_the_json_policy(self):
        self.allow()
        count = {"files": 0, "bytes": 0}
        self.assertTrue(self.upload(count=count))
        self.assertEqual(self.gcs.keys(), [self.KEY] + self.map)
        r = self.gcs.requests[0]
        self.assertEqual((r["method"], r["path"]), ("POST", "/test-project-mc-maps/"))
        self.assertEqual(r["parts"][1], ("Content-Type", b"application/json"))
        self.assertEqual(r["parts"][-1][1], b'{"v":1,"world":"world","seed":"' + SEED.encode() + b'","version":"26.4.1"}')
        self.assertEqual(count["files"], 3)                        # not counted: it does not make the map newer
        self.assertEqual((self.gcs.opened, self.gcs.closed), (1, 1))
        with open(os.path.join(self.a.MAPS, ".uploaded-world.json")) as f:
            self.assertEqual(sorted(json.load(f)), ["map.json", "markers.json", "over/0/0_0.png"])    # no note of it either
        self.assertNotIn(SEED, json.dumps(self.logs))              # never in the log

    def test_it_is_sent_every_pass_because_the_page_may_have_deleted_it(self):
        self.allow()
        self.assertTrue(self.upload())
        self.assertTrue(self.upload())
        self.assertEqual(self.gcs.keys(), [self.KEY] + self.map + [self.KEY])
        count = {"files": 0, "bytes": 0}
        self.assertTrue(self.upload(count=count))
        self.assertEqual(count, {"files": 0, "bytes": 0})          # so a live pass that changed nothing tells no one

    def test_a_live_pass_sends_it_to_the_same_place(self):
        self.allow()
        self.assertTrue(self.upload(live=True))
        self.assertEqual(self.gcs.keys()[0], self.KEY)             # not under live/: one file for a world
        self.assertTrue(all(k.startswith("maptiles/world/live/") for k in self.gcs.keys()[1:]))

    def test_switched_off_between_the_drawing_and_the_upload(self):
        self.allow()
        self.allow(False)
        self.assertTrue(self.upload())
        self.assertEqual(self.gcs.keys(), self.map)
        self.assertFalse(os.path.exists(self.seed_path))

    def test_what_the_renderer_wrote_is_checked(self):
        self.allow()
        bad = {"not JSON": b"{", "a list": b"[]", "another world": seed_doc("other"), "a number": json.dumps(
                   {"v": 1, "world": "world", "seed": int(SEED), "version": ""}).encode(),
               "past 64 bits": seed_doc("world", "9223372036854775808"), "a word": seed_doc("world", "glacier"),
               "a zero in front": seed_doc("world", "007"), "another version": json.dumps({"v": 2, "world": "world", "seed": "5"}).encode(),
               "too large": seed_doc("world", pad="x" * 5000), "deep": b"[" * 100000}
        for why, raw in bad.items():
            write(self.seed_path, raw)
            if why != "too large":                               # (that one is read_small's limit: not read at all)
                self.assertIsNone(self.a.clean_seed(raw, "world"), why)
            self.gcs.requests.clear()
            self.upload()
            self.assertNotIn(self.KEY, self.gcs.keys(), why)
        for version in ("<script>", "26.4.1\n", 26, None, "x" * 33):
            raw = json.dumps({"v": 1, "world": "world", "seed": "5", "version": version, "more": "<b>"}).encode()
            self.assertEqual(self.a.clean_seed(raw, "world"), b'{"v":1,"world":"world","seed":"5","version":""}', version)
        for seed in ("0", "-1", "9223372036854775807", "-9223372036854775808"):
            self.assertEqual(json.loads(self.a.clean_seed(seed_doc("world", seed), "world"))["seed"], seed)

    def test_a_link_is_not_followed(self):
        self.allow()
        real = os.path.join(self.tmp.name, "elsewhere.json")
        write(real, seed_doc("world"))
        os.remove(self.seed_path)
        os.symlink(real, self.seed_path)
        self.assertTrue(self.upload())
        self.assertEqual(self.gcs.keys(), self.map)

    def test_if_it_does_not_go_up_the_map_still_does(self):
        self.allow()
        self.gcs.answers = [403]
        self.assertTrue(self.upload())
        self.assertEqual(self.gcs.keys(), [self.KEY] + self.map)
        self.assertIn("map upload: the seed file was refused (HTTP 403)", self.logs)
        self.tile("over/0/0_0.png", b"tile one again")
        self.gcs.answers = [OSError("reset")]
        self.assertTrue(self.upload())
        self.assertEqual(self.gcs.keys()[-1], "maptiles/world/over/0/0_0.png")
        self.assertNotIn(SEED, json.dumps(self.logs))

    def test_the_policy_is_for_this_world_or_nothing_goes(self):
        self.allow()
        other = self.a.parse_map_policy(json.dumps(__import__("test_agent_map").policy_doc("other")), 1_800_000_000)
        self.assertFalse(self.a.upload_map("world", other, self.out, self.stop, connect=self.gcs.connect))
        self.assertEqual(self.gcs.requests, [])

    def test_the_file_is_not_one_of_the_maps_files(self):
        self.assertNotIn("seed.json", self.a.map_files(self.out))
        self.assertIsNone(self.a.MAP_FILE_RE.fullmatch("seed.json"))
        with open(os.path.join(ROOT, "scripts", "mc-agent.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertEqual(len(re.findall(r"SEED_NAME\b", src)), 4)     # its name, forget_seed, and the upload (read, key)


class Docs(unittest.TestCase):
    """What used to say "the seed is never read" says what is true now."""

    def read(self, *path):
        with open(os.path.join(ROOT, *path), encoding="utf-8") as f:
            return f.read()

    def test_no_file_still_says_the_seed_is_never_read(self):
        for path in (("scripts", "mc-map", "mc-map.py"), ("scripts", "mc-agent.py"), ("functions", "main.py"), ("functions", "maps.py"),
                     ("docs", "ARCHITECTURE.md"), ("docs", "OPERATIONS.md"), ("docs", "PRIVACY.md"), ("docs", "DECISIONS.md"),
                     ("docs", "ROADMAP.md"), ("README.md",)):
            if not os.path.exists(os.path.join(ROOT, *path)):
                continue
            text = re.sub(r"\s+", " ", self.read(*path))
            for gone in ("seed is never read", "The seed (WorldGenSettings) is never read", "never reads a world's seed",
                         "never reads, stores or sends a world's seed", "Nothing reads or sends a seed for the map yet",
                         "nothing in this section reads, stores or sends one"):
                self.assertNotIn(gone, text, path)

    def test_the_docs_say_where_it_is_read_and_how_it_leaves(self):
        arch = re.sub(r"\s+", " ", self.read("docs", "ARCHITECTURE.md"))
        for word in ("/api/map/seed", "world_gen_settings.dat", "maptiles/<world>/seed.json", "Allow spoilers"):
            self.assertIn(word, arch)
        viewer = re.sub(r"\s+", " ", self.read("docs", "SEED-VIEWER.md"))
        self.assertNotIn("There is no seed endpoint", viewer)
        self.assertIn("`GET /api/map/seed`", viewer)
        self.assertIn("is never called from this page", viewer)
        ops = re.sub(r"\s+", " ", self.read("docs", "OPERATIONS.md"))
        self.assertIn("Predictions appear after the next map update.", ops)


if __name__ == "__main__":
    unittest.main()
