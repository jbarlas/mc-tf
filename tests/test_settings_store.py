"""The settings record in the state bucket (functions/state.py, state.tf).

settings.json is the system of record for what mc-config holds (worlds, players and ops, the
delete queue); mc-config in the VM's metadata is a copy the page pushes for the agent. roles.json
holds the moderators added on the page and never reaches the VM. Every write is conditional on
the generation read. Covers: first-run migration, generation conflicts, recovery when the VM was
replaced (metadata reset), removed players staying removed, rollback, and the Terraform side.
Tests never call real GCP (FakeCompute, FakeGCS)."""

import json
import os
import re
import unittest

from helpers import MOD_EMAIL, OWNER_EMAIL, ROOT, FakeCompute, FakeGCS, FakeRequest, id_token, load_main

KEY = "friend-token"
BUCKET = "mc-state-test"
W = {"seed": "", "mode": "survival", "difficulty": "hard", "level_type": "normal", "hardcore": False, "created": 0}
SAVED = {"v": 1, "rev": 7, "world": "castle",
         "worlds": {"world": W, "castle": dict(W, title="Castle", created=1700000000)},
         "players": [{"name": "OwnerName", "op": True}, {"name": "Newcomer", "op": False}], "delete": []}
TFVARS_PLAYERS = [{"name": "OwnerName", "op": True}, {"name": "Friend_1", "op": False}]   # FakeCompute's mc-defaults
HELPER = "helper.person@example.org"


class Base(unittest.TestCase):
    env = {"MODERATOR_EMAILS": MOD_EMAIL, "STATE_BUCKET": BUCKET}

    def setUp(self):
        self.main = load_main(**self.env)
        self.main.ping_cached = lambda host, port: None
        self.api = FakeCompute(self.main)
        self.main._api = self.api
        self.gcs = FakeGCS(BUCKET)
        self.main._gcs_request = self.gcs
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in self.env])

    # ---- helpers
    def call(self, method, path, body=None, email=OWNER_EMAIL):
        out, code, _ = self.main.page(FakeRequest(method, path, KEY, body, gtoken=id_token(email=email) if email else None))
        return code, json.loads(out)

    def status(self, email=OWNER_EMAIL):
        return self.call("GET", "/api/status", email=email)

    def meta(self):
        return {i["key"]: i["value"] for i in self.api.inst["metadata"]["items"]}

    def set_meta(self, key, value):
        items = [i for i in self.api.inst["metadata"]["items"] if i["key"] != key]
        if value is not None:
            items.append({"key": key, "value": value if isinstance(value, str) else json.dumps(value)})
        self.api.inst["metadata"] = {"fingerprint": "f-outside", "items": items}

    def vm_copy(self, stamp=False):
        """The VM's mc-config: the settings, without the page's generation stamp (stamp=True: as it is)."""
        raw = self.meta().get("mc-config")
        doc = json.loads(raw) if raw else None
        return doc if stamp or doc is None else {k: v for k, v in doc.items() if k != "gen"}

    def record(self):
        return self.gcs.live("settings.json")

    def stale(self):
        """Let every cached read run out, as if time had passed."""
        self.main._settings.forget()
        self.main._roles_record.forget()
        self.main._roles_cache[:] = [0.0, None]

    def replace_vm(self):
        """Terraform recreated the instance: its metadata is what Terraform writes, nothing the page wrote."""
        self.api.inst["metadata"] = {"fingerprint": "f-new-vm", "items": [
            i for i in self.api.inst["metadata"]["items"] if i["key"] in ("startup-script", "mc-defaults")]}
        self.stale()


class Migration(Base):
    def test_first_read_adopts_the_vms_mc_config(self):
        self.set_meta("mc-config", SAVED)
        code, st = self.status()
        self.assertEqual(code, 200, st)
        self.assertEqual(self.record(), SAVED)
        self.assertEqual(sorted(w["name"] for w in st["worlds"]), ["castle", "world"])
        # Created only if absent: the first write was conditional on generation 0.
        writes = [c for c in self.gcs.calls if c[0] == "POST" and c[2]["name"] == "settings.json"]
        self.assertEqual(writes[0][2]["ifGenerationMatch"], "0")
        self.assertEqual(writes[0][2]["name"], "settings.json")

    def test_first_read_with_nothing_saved_uses_the_defaults(self):
        self.status()
        rec = self.record()
        self.assertEqual(rec["players"], TFVARS_PLAYERS)
        self.assertEqual(list(rec["worlds"]), ["world"])
        self.assertEqual(rec["worlds"]["world"]["difficulty"], "hard")
        self.assertEqual(self.vm_copy(), rec)   # and the VM gets the same

    def test_an_existing_record_is_never_replaced_by_metadata(self):
        self.gcs.put("settings.json", SAVED)
        self.set_meta("mc-config", dict(SAVED, rev=3, players=TFVARS_PLAYERS, world="world"))
        self.status()
        self.assertEqual(self.record(), SAVED)
        self.assertEqual(self.vm_copy(), SAVED)
        self.assertEqual([c for c in self.gcs.calls if c[0] == "POST" and c[2]["name"] == "settings.json"], [])

    def test_a_record_that_isnt_ours_is_never_migrated_over_or_reseeded(self):
        self.gcs.put("settings.json", b"{not json")
        self.set_meta("mc-config", SAVED)
        code, st = self.status()
        self.assertEqual(code, 200)                       # the page still answers, from the VM's copy
        self.assertEqual(st["players"], [{"name": "OwnerName", "op": True}, {"name": "Newcomer", "op": False}])
        code, st = self.call("POST", "/api/players", {"action": "add", "name": "Someone"})
        self.assertEqual(code, 503, st)                   # but nothing is changed
        self.assertEqual(self.gcs.versions["settings.json"][-1][1], b"{not json")
        self.assertEqual(self.vm_copy(), SAVED)

    def test_two_firsts_at_once_keep_the_one_that_won(self):
        self.set_meta("mc-config", SAVED)
        real = self.gcs.__call__
        other = dict(SAVED, rev=8, players=[{"name": "OwnerName", "op": True}])

        def racing(method, url, **kw):
            if method == "POST" and not self.gcs.versions.get("settings.json"):
                self.gcs.put("settings.json", other)   # another instance made it first
            return real(method, url, **kw)
        self.main._gcs_request = racing
        self.status()
        self.assertEqual(self.record(), other)
        self.assertEqual(self.vm_copy(), other)


class Writes(Base):
    def setUp(self):
        super().setUp()
        self.gcs.put("settings.json", SAVED)
        self.set_meta("mc-config", SAVED)

    def test_a_change_goes_to_the_record_then_the_vm(self):
        gen = self.gcs.generation("settings.json")
        code, st = self.call("POST", "/api/players", {"action": "add", "name": "Someone"})
        self.assertEqual(code, 200, st)
        rec = self.record()
        self.assertEqual(rec["rev"], 8)
        self.assertIn({"name": "Someone", "op": False}, rec["players"])
        self.assertEqual(self.vm_copy(), rec)
        post = [c for c in self.gcs.calls if c[0] == "POST" and c[2]["name"] == "settings.json"][-1]
        self.assertEqual(post[2]["ifGenerationMatch"], str(gen))
        self.assertEqual(len(self.gcs.versions["settings.json"]), 2)   # the earlier version is kept

    def test_a_write_from_elsewhere_in_between_is_a_conflict_not_an_overwrite(self):
        self.status()                                               # the page has read (and cached) rev 7
        theirs = dict(SAVED, players=SAVED["players"] + [{"name": "Theirs", "op": False}])
        self.gcs.put("settings.json", theirs)                       # same rev, new generation
        code, st = self.call("POST", "/api/players", {"action": "add", "name": "Mine"})
        self.assertEqual(code, 409, st)
        self.assertIn("changed somewhere else", st["error"])
        self.assertEqual(self.record(), theirs)                     # theirs stands
        self.assertEqual(self.vm_copy(), SAVED)                     # and nothing half-done reached the VM
        code, st = self.call("POST", "/api/players", {"action": "add", "name": "Mine"})   # trying again works
        self.assertEqual(code, 200, st)
        self.assertEqual([p["name"] for p in self.record()["players"]], ["OwnerName", "Newcomer", "Theirs", "Mine"])

    def test_a_change_made_from_an_older_rev_is_refused(self):
        self.status()
        self.gcs.put("settings.json", dict(SAVED, rev=9))
        self.main._settings.forget()       # the page sees rev 9, but the change below was made from rev 7
        inst = self.main.get_instance()
        with self.assertRaises(self.main.SettingsConflict):
            self.main.save_config(inst, dict(SAVED, players=[]))
        self.assertEqual(self.record()["rev"], 9)

    def test_the_vm_copy_failing_doesnt_lose_the_change(self):
        real = self.api.__call__
        broken = [True]

        def flaky(method, url, timeout=15, **kw):
            if url.endswith("/setMetadata") and broken[0]:
                raise self.main.ComputeError("setMetadata: HTTP 412: fingerprint")
            return real(method, url, timeout, **kw)
        self.main._api = flaky
        code, st = self.call("POST", "/api/players", {"action": "remove", "name": "Newcomer"})
        self.assertEqual(code, 200, st)                             # the record has it: the change is made
        self.assertNotIn("Newcomer", [p["name"] for p in self.record()["players"]])
        self.assertIn("Newcomer", [p["name"] for p in self.vm_copy()["players"]])
        broken[0] = False
        self.status()                                               # the next status check copies it
        self.assertEqual(self.vm_copy(), self.record())

    def test_a_fingerprint_race_is_retried(self):
        # Something else (an apply, the waypoint sync) changed other metadata between the read and
        # the copy: the copy is written again on a fresh read, and the owner sees no error.
        real = self.api.__call__
        raced = []

        def race(method, url, timeout=15, **kw):
            if url.endswith("/setMetadata") and not raced:
                raced.append(1)
                raise self.main.ComputeError("setMetadata: HTTP 412: fingerprint")
            return real(method, url, timeout, **kw)
        self.main._api = race
        code, st = self.call("POST", "/api/players", {"action": "add", "name": "Someone"})
        self.assertEqual(code, 200, st)
        self.assertEqual(raced, [1])
        self.assertEqual(self.vm_copy(), self.record())

    def test_store_down_changes_nothing_and_says_so(self):
        self.status()
        self.gcs.fail = 503
        self.stale()
        code, st = self.call("POST", "/api/players", {"action": "add", "name": "Someone"})
        self.assertEqual(code, 503, st)
        self.assertIn("can't be read right now", st["error"])
        self.assertEqual(self.vm_copy(), SAVED)
        code, st = self.status()
        self.assertEqual(code, 200)                                  # status still answers (the VM's copy)


class VMReplaced(Base):
    def setUp(self):
        super().setUp()
        self.gcs.put("settings.json", SAVED)
        self.set_meta("mc-config", SAVED)
        self.status()

    def test_status_check_restores_the_vms_copy_from_the_record(self):
        self.replace_vm()
        code, st = self.status()
        self.assertEqual(code, 200)
        self.assertEqual(self.vm_copy(), SAVED)
        self.assertEqual(sorted(w["name"] for w in st["worlds"]), ["castle", "world"])
        self.assertEqual(self.record(), SAVED)                         # never re-seeded from tfvars

    def test_start_pushes_the_settings_before_the_vm_boots(self):
        self.replace_vm()
        self.api.calls.clear()
        code, st = self.call("POST", "/api/start", {})
        self.assertEqual(code, 200, st)
        tails = [c[1] for c in self.api.calls]
        self.assertIn("/setMetadata", tails)
        self.assertLess(tails.index("/setMetadata"), tails.index("/start"))
        self.assertEqual(self.vm_copy(), SAVED)

    def test_start_is_refused_when_the_record_cant_be_read(self):
        self.replace_vm()
        self.gcs.fail = 500
        code, st = self.call("POST", "/api/start", {})
        self.assertEqual(code, 503, st)
        self.assertNotIn("/start", [c[1] for c in self.api.calls])   # never boots on the tfvars defaults

    def test_removed_players_stay_removed_after_a_metadata_reset(self):
        code, st = self.call("POST", "/api/players", {"action": "remove", "name": "Newcomer"})
        self.assertEqual(code, 200, st)
        # Friend_1 is in the tfvars seed (mc-defaults) but was never on the saved list.
        self.replace_vm()
        self.assertIsNone(self.vm_copy())
        code, st = self.status()
        names = [p["name"] for p in st["players"]]
        self.assertEqual(names, ["OwnerName"])
        self.assertEqual([p["name"] for p in self.vm_copy()["players"]], ["OwnerName"])
        self.call("POST", "/api/start", {})
        self.assertEqual([p["name"] for p in self.vm_copy()["players"]], ["OwnerName"])
        self.assertEqual([p["name"] for p in self.record()["players"]], ["OwnerName"])

    def test_metadata_reset_to_the_defaults_as_mc_config_is_overwritten_too(self):
        # A hand edit (or an old page) left mc-config with the tfvars list and an old rev.
        self.set_meta("mc-config", {"v": 1, "rev": 2, "world": "world", "worlds": {"world": W},
                                    "players": TFVARS_PLAYERS, "delete": []})
        self.stale()
        self.status()
        self.assertEqual(self.vm_copy(), SAVED)

    def test_a_rolled_back_record_reaches_the_vm_with_a_rev_it_hasnt_seen(self):
        code, _ = self.call("POST", "/api/players", {"action": "add", "name": "Mistake"})
        self.assertEqual(code, 200)
        self.assertEqual(self.vm_copy()["rev"], 8)
        self.gcs.put("settings.json", SAVED)        # the owner copies the earlier version back (rev 7)
        self.stale()
        self.status()
        rec = self.record()
        self.assertEqual(rec["rev"], 9)             # the agent applies any rev it hasn't applied
        self.assertNotIn("Mistake", [p["name"] for p in rec["players"]])
        self.assertEqual(self.vm_copy(), rec)


class Stamp(Base):
    """The VM's copy carries the generation of the record it came from, so the page can tell its
    own copies from ones older page code wrote (a downgrade, or the old revision during a deploy)."""

    def setUp(self):
        super().setUp()
        self.gcs.put("settings.json", SAVED)
        self.set_meta("mc-config", SAVED)
        self.status()

    def test_the_copy_is_stamped_with_the_records_generation(self):
        self.call("POST", "/api/players", {"action": "add", "name": "Someone"})
        self.assertEqual(self.vm_copy(stamp=True)["gen"], self.gcs.generation("settings.json"))
        self.assertNotIn("gen", self.record())

    def test_a_change_older_page_code_made_after_the_record_is_kept(self):
        # Downgraded, the old page removed Newcomer straight in metadata (no stamp, a higher rev).
        older = dict(SAVED, rev=8, players=[{"name": "OwnerName", "op": True}])
        self.set_meta("mc-config", older)
        self.stale()
        self.status()                                   # upgraded again
        self.assertEqual(self.record(), older)          # the removal is kept, not undone
        self.assertEqual(self.vm_copy(), older)
        self.call("POST", "/api/start", {})
        self.assertEqual([p["name"] for p in self.vm_copy()["players"]], ["OwnerName"])

    def test_an_older_copy_with_a_lower_rev_still_loses(self):
        self.set_meta("mc-config", dict(SAVED, rev=3, players=TFVARS_PLAYERS))
        self.stale()
        self.status()
        self.assertEqual(self.record(), SAVED)
        self.assertEqual(self.vm_copy(), SAVED)

    def test_migration_from_a_copy_the_validator_tidies_is_not_a_rollback(self):
        # mc-config with something the validator drops: the record is the tidied form, same rev.
        self.gcs.versions.clear()
        self.set_meta("mc-config", dict(SAVED, extra="dropped"))
        self.stale()
        events = []
        real = self.main.log_event
        self.main.log_event = lambda level, msg: events.append(msg) or real(level, msg)
        self.status()
        self.status()
        self.assertEqual(self.record(), SAVED)
        self.assertEqual(self.record()["rev"], 7)       # not bumped
        self.assertFalse([e for e in events if "earlier version" in e or "older version" in e], events)


class RollbackDropsDeletes(Base):
    def test_a_rolled_back_version_never_deletes_a_restored_world(self):
        # The old version still lists "lost" (deleted then, restored from a backup since) in its queue.
        old = dict(SAVED, delete=["lost"])
        self.gcs.put("settings.json", old)
        self.set_meta("mc-config", old)
        self.status()
        self.call("POST", "/api/players", {"action": "add", "name": "Later"})   # a newer version (rev 8)
        self.gcs.put("settings.json", old)                                        # the owner rolls back to it
        self.stale()
        self.status()
        self.assertEqual(self.record()["delete"], [])
        self.assertEqual(self.vm_copy()["delete"], [])
        self.assertEqual(self.vm_copy()["rev"], 9)


class StalePush(Base):
    def test_a_retried_push_never_puts_an_older_version_back(self):
        self.gcs.put("settings.json", SAVED)
        self.set_meta("mc-config", SAVED)
        self.status()
        newer = dict(SAVED, rev=9, players=[{"name": "OwnerName", "op": True}])   # another copy of the page saved...
        real = self.api.__call__
        raced = []

        def race(method, url, timeout=15, **kw):
            if url.endswith("/setMetadata") and not raced:
                raced.append(1)
                self.gcs.put("settings.json", newer)                                # ...and pushed, meanwhile
                self.api.inst["metadata"]["items"] = [i for i in self.api.inst["metadata"]["items"]
                                                      if i["key"] != "mc-config"] + [
                    {"key": "mc-config", "value": json.dumps(newer)}]
                raise self.main.ComputeError("setMetadata: HTTP 412: fingerprint")
            return real(method, url, timeout, **kw)
        self.main._api = race
        inst = self.main.get_instance()
        self.main.push_config(inst, dict(SAVED, rev=8), 1)
        self.assertEqual(self.vm_copy(), newer)


class StartDuringOutage(Base):
    def test_start_uses_the_vms_copy_when_the_record_cant_be_read(self):
        self.gcs.put("settings.json", SAVED)
        self.set_meta("mc-config", SAVED)
        self.status()
        self.gcs.fail = 503
        self.stale()
        code, st = self.call("POST", "/api/start", {})
        self.assertEqual(code, 200, st)                  # a blip doesn't block a start...
        self.assertIn("/start", [c[1] for c in self.api.calls])
        self.assertEqual(self.vm_copy(), SAVED)          # ...and the VM boots on the page's last copy


class Roles(Base):
    def roles(self):
        return self.gcs.live("roles.json")

    def change(self, action, email):
        return self.call("POST", "/api/roles", {"action": action, "email": email})

    def test_mc_roles_moves_into_the_bucket_and_off_the_vm(self):
        old = {"v": 1, "moderators": [HELPER], "history": [{"at": 1700000000, "op": "add", "email": HELPER}]}
        self.set_meta("mc-roles", old)
        code, st = self.status(email=HELPER)
        self.assertEqual(st["role"], "moderator")
        self.assertEqual(self.roles(), old)
        self.status()                                # the next status check takes it off the VM
        self.assertNotIn("mc-roles", self.meta())
        self.assertEqual(self.status(email=HELPER)[1]["role"], "moderator")

    def test_roles_never_reach_the_vm_again(self):
        self.status()
        self.api.calls.clear()
        code, st = self.change("add", HELPER)
        self.assertEqual(code, 200, st)
        self.assertEqual(self.roles()["moderators"], [HELPER])
        self.assertNotIn("mc-roles", self.meta())
        self.assertFalse(any(c[2] and any(i["key"] == "mc-roles" for i in c[2]["items"])
                             for c in self.api.calls if c[1] == "/setMetadata"))
        self.assertEqual(self.status(email=HELPER)[1]["role"], "moderator")
        code, st = self.change("remove", HELPER)
        self.assertEqual(code, 200, st)
        self.assertEqual(self.status(email=HELPER)[1]["role"], "friend")
        self.assertNotIn(HELPER, json.dumps(self.meta()))

    def test_a_removed_moderator_stays_removed_after_the_vm_is_replaced(self):
        self.change("add", HELPER)
        self.change("remove", HELPER)
        self.replace_vm()
        self.set_meta("mc-roles", {"v": 1, "moderators": [HELPER], "history": []})   # an old copy turns up
        self.assertEqual(self.status(email=HELPER)[1]["role"], "friend")

    def test_a_roles_change_from_elsewhere_in_between_is_a_conflict(self):
        self.change("add", HELPER)
        real = self.gcs.__call__

        def racing(method, url, **kw):
            if method == "POST" and kw.get("params", {}).get("name") == "roles.json":
                self.gcs.put("roles.json", {"v": 1, "moderators": [], "history": []})
            return real(method, url, **kw)
        self.main._gcs_request = racing
        code, st = self.change("add", "second@example.org")
        self.assertEqual(code, 409, st)
        self.assertEqual(self.roles()["moderators"], [])

    def test_an_invalid_roles_record_counts_as_nobody_and_isnt_remade(self):
        self.gcs.put("roles.json", b"[]")
        self.set_meta("mc-roles", {"v": 1, "moderators": [HELPER], "history": []})
        self.assertEqual(self.status(email=HELPER)[1]["role"], "friend")
        self.assertEqual(self.gcs.versions["roles.json"][-1][1], b"[]")

    def test_rolling_settings_back_never_touches_roles(self):
        self.change("add", HELPER)
        self.change("remove", HELPER)
        self.assertNotIn("moderators", self.record())
        self.assertNotIn(HELPER, json.dumps(self.record()))


# ---- The existing world, player and queue suites, run again with the bucket on --------------
# They check the VM's mc-config (FakeCompute.config(), which leaves out the stamp), so they also
# prove the copy the agent reads is what the old metadata-only page would have written.
import test_main   # noqa: E402
import test_queue  # noqa: E402


def with_bucket(cls):
    class WithBucket(cls):
        env = {**cls.env, "STATE_BUCKET": BUCKET}

        def setUp(self):
            self.gcs = FakeGCS(BUCKET)   # the cloud: kept when a test reloads the page function
            super().setUp()
            if hasattr(self, "main"):
                self.main._gcs_request = self.gcs

        def fresh(self, *a, **kw):   # test_queue: a new cloud, so a new (empty) bucket too
            self.gcs = FakeGCS(BUCKET)
            super().fresh(*a, **kw)

        def load(self, **env):   # test_queue: every (re)load of main gets the same bucket
            super().load(**env)
            self.main._gcs_request = self.gcs

        def cfg(self):           # test_queue reads the VM's copy raw: the settings without the stamp
            return {k: v for k, v in super().cfg().items() if k != "gen"}

        def tearDown(self):
            super().tearDown()
            cfg = self.api.config()
            if cfg is not None and self.gcs.live("settings.json") is not None:
                self.assertEqual(cfg, self.gcs.live("settings.json"))   # the VM's copy is the record
    WithBucket.__name__ = WithBucket.__qualname__ = cls.__name__ + "WithBucket"
    return WithBucket


WorldsWithBucket = with_bucket(test_main.Worlds)
FixesWithBucket = with_bucket(test_main.Fixes)
PlayersWithBucket = with_bucket(test_main.Players)
FriendNoAdoptWithBucket = with_bucket(test_main.FriendNoAdopt)
CreateWhileOffWithBucket = with_bucket(test_queue.CreateWhileOff)
ColdStartWithBucket = with_bucket(test_queue.ColdStart)
AuthorsWithBucket = with_bucket(test_queue.Authors)
NamesWithBucket = with_bucket(test_queue.Names)


class NoBucket(unittest.TestCase):
    """Without STATE_BUCKET (an older deployment's environment, and the other tests) the page
    works exactly as before: mc-config and mc-roles in metadata are the record."""

    def test_metadata_only(self):
        main = load_main(MODERATOR_EMAILS=MOD_EMAIL)
        api = FakeCompute(main)
        main._api = api

        def no_gcs(*a, **k):
            raise AssertionError("no state bucket: no Cloud Storage call")
        main._gcs_request = no_gcs
        out, code, _ = main.page(FakeRequest("POST", "/api/players", KEY, {"action": "add", "name": "Someone"},
                                             gtoken=id_token(email=OWNER_EMAIL)))
        self.assertEqual(code, 200, out)
        self.assertIn("Someone", [p["name"] for p in api.config()["players"]])


class Terraform(unittest.TestCase):
    def read(self, name):
        with open(os.path.join(ROOT, name)) as f:
            return f.read()

    def test_bucket_is_versioned_kept_and_private(self):
        tf = self.read("state.tf")
        bucket = tf[tf.index('resource "google_storage_bucket" "state"'):]
        bucket = bucket[:bucket.index("\n}\n")]
        self.assertRegex(bucket, r"versioning \{\s*enabled = true\s*\}")
        self.assertIn("prevent_destroy = true", bucket)
        self.assertIn('public_access_prevention    = "enforced"', bucket)
        self.assertIn("uniform_bucket_level_access = true", bucket)
        self.assertNotIn("force_destroy               = true", bucket)
        self.assertIn("num_newer_versions", bucket)

    def test_page_gets_only_object_permissions_on_this_bucket(self):
        tf = self.read("state.tf")
        role = re.search(r'resource "google_project_iam_custom_role" "state_objects" \{(.*?)\n\}', tf, re.S).group(1)
        perms = sorted(re.findall(r'"(storage\.[a-z.]+)"', role))
        self.assertEqual(perms, ["storage.objects.create", "storage.objects.delete", "storage.objects.get",
                                 "storage.objects.list"])
        grants = re.findall(r'resource "google_storage_bucket_iam_member" "(\w+)" \{(.*?)\n\}', tf, re.S)
        self.assertEqual([g[0] for g in grants], ["page_state"])
        self.assertIn("google_service_account.page.email", grants[0][1])
        self.assertIn("google_storage_bucket.state.name", grants[0][1])
        self.assertNotIn("google_project_iam_member", tf)     # nothing project-wide

    def test_deleted_versions_can_still_be_recovered(self):
        tf = self.read("state.tf")
        self.assertRegex(tf, r"soft_delete_policy \{\s*retention_duration_seconds = 2592000")

    def test_the_vm_waits_for_the_pages_settings(self):
        vm = self.read("vm.tf")
        self.assertRegex(vm, r'mc-settings-record\s*=\s*"required"')
        agent = self.read("scripts/mc-agent.py")
        self.assertIn('RECORD_KEY = "mc-settings-record"', agent)

    def test_only_the_page_is_told_about_the_bucket(self):
        self.assertIn("STATE_BUCKET", self.read("page.tf"))
        for other in ("vm.tf", "backup.tf", "budget.tf"):
            self.assertNotIn("STATE_BUCKET", self.read(other))
            self.assertNotIn("google_storage_bucket.state", self.read(other))


if __name__ == "__main__":
    unittest.main()
