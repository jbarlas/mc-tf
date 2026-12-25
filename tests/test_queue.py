"""Asked for while the server is off: it is started, and the request runs when it is up.

A new world: the page sends its name, the folder is chosen by the server, and the settings are
the queue (the VM's agent makes the world when it is up). A download: the request waits in the
VM's metadata. Each can be cancelled before it runs, runs once, and respects what stops a start."""

import json
import time
import unittest

from helpers import FakeCompute, MOD_EMAIL, load_main
from test_roles import KEY, SECOND, WORLD
import test_roles

NEW = dict(WORLD, title="Spring Build")
DAY = time.strftime("%Y-%m-%d", time.gmtime())


class Queue(test_roles.Base):
    env = dict(test_roles.Base.env, BACKUP_URL="https://backup.example", EXPORT_BUCKET="bkt",
               PAGE_SA="page@p.iam.gserviceaccount.com")

    def load(self, **env):
        self.main = load_main(**dict(self.env, **env))
        self.main.ping_cached = lambda host, port: None
        self.main.call_backup = lambda action, timeout=30, **args: {"ok": True, "backups": []}
        self.main.kick_backup = lambda: None
        self.main.sign_blob = lambda payload: b"\x01"

    def fresh(self, status="TERMINATED", labels=None, guest=None, config=None, restoring=False):
        self.load()
        self.api = FakeCompute(self.main, status=status, labels=labels, guest=guest)
        self.api.inst["metadata"]["items"].append({"key": "mc-config", "value": json.dumps(config or SECOND)})
        self.main._api = self.api
        if restoring:   # the world disk is off the VM while it is replaced: nobody may start it
            self.api.inst["disks"] = [d for d in self.api.inst["disks"] if d.get("boot")]

    def cfg(self):
        return json.loads(self.items()["mc-config"])

    def items(self):
        return {i["key"]: i["value"] for i in self.api.inst["metadata"]["items"]}

    def did(self, tail):
        return sum(1 for c in self.api.calls if c[0] == "POST" and c[1] == tail)

    def up(self, **guest):
        """The VM is up and its agent reports (from this boot)."""
        self.main._api = self.api   # (reads work again, if a test made them fail)
        self.api.inst["status"] = "RUNNING"
        self.api.inst["lastStartTimestamp"] = "2020-01-01T00:00:00+00:00"   # (the fake's clock: before any report)
        c = self.cfg()
        self.api.guest = dict({"at": int(time.time()), "rev": c["rev"], "world": c["world"], "phase": "idle",
                               "worlds": [], "others": []}, **guest)
        self.main._guest_cache[:] = [0.0, None]

    def cold(self, **env):
        """The page function starts afresh (as after every idle spell): the cloud is as it was,
        nothing is remembered in memory."""
        self.load(**env)
        self.api.main = self.main
        self.main._api = self.api

    def off(self, ran=True):
        """The VM is off. ran: it has run and stopped since now (else: it never started)."""
        self.api.inst["status"] = "TERMINATED"
        self.api.guest = None
        if ran:
            self.api.inst["lastStartTimestamp"] = "2999-01-01T00:00:00+00:00"
            self.api.inst["lastStopTimestamp"] = "2999-01-01T01:00:00+00:00"
        else:   # its last run ended long before
            self.api.inst["lastStopTimestamp"] = "2020-01-02T00:00:00+00:00"
        self.main._guest_cache[:] = [0.0, None]

    def booted(self, ago=-1, read="absent", asked=None):
        """The VM is RUNNING, started `ago` seconds ago (after the world was asked for), and the
        look at its report: "absent" (nothing written yet), "failed" (the API call fails),
        "garbage" (something is there that can't be used)."""
        from datetime import datetime, timezone
        self.api.inst["status"] = "RUNNING"
        self.api.inst["lastStartTimestamp"] = datetime.fromtimestamp(time.time() - ago, timezone.utc).isoformat()
        if asked is not None:   # when the world was asked for
            c = self.cfg()
            c["worlds"][c["world"]]["created"] = int(asked)
            self.api.inst["metadata"]["items"] = [i if i["key"] != "mc-config" else {"key": "mc-config", "value": json.dumps(c)}
                                                  for i in self.api.inst["metadata"]["items"]]
        self.api.guest = "not a report" if read == "garbage" else None
        if read == "failed":
            real = self.api

            def flaky(method, url, timeout=15, **kw):
                if "getGuestAttributes" in url:
                    raise self.main.ComputeError("HTTP 503")
                return real(method, url, timeout=timeout, **kw)
            self.main._api = flaky
        else:
            self.main._api = self.api
        self.main._guest_cache[:] = [0.0, None]

    def made(self, folder):
        self.up(world=folder, worlds=[{"name": folder, "mb": 3, "played": 1, "made": True}])

    def create(self, role="moderator", **more):
        code, out = self.as_role(role, "POST", "/api/world/create", dict(NEW, **more))
        self.assertEqual(code, 200, out)
        return out["created"]

    def by(self, email):
        return self.main.author_id(self.main.email_key(email))

    def me(self, role):
        return self.as_role(role, "GET", "/api/status")[1]["me"]

    def queued(self, role="moderator"):
        return self.as_role(role, "GET", "/api/status")[1].get("queued")


class FolderNames(unittest.TestCase):
    def setUp(self):
        self.main = load_main()
        self.at = 1798070400  # 2026-12-24

    def name(self, title, taken=(), rand=lambda n: "a3f9"):
        return self.main.world_folder(title, self.at, set(taken), rand)

    def test_the_date_the_name_in_plain_letters_and_a_random_tail(self):
        self.assertEqual(self.name("Spring Build"), "2026-12-24-spring-build-a3f9")
        self.assertEqual(self.name("  Caf\u00e9 -- du_Monde!! "), "2026-12-24-cafe-du-monde-a3f9")
        for title in ("\U0001f332\U0001f332", "\u4e16\u754c", "---"):
            self.assertEqual(self.name(title), "2026-12-24-world-a3f9", title)   # nothing usable in it
        self.assertRegex(self.main.world_folder("Spring Build", self.at, set()), r"^2026-12-24-spring-build-[0-9a-f]{4}$")

    def test_fits_in_32_and_is_always_a_valid_name(self):
        long = self.name("The Extremely Long Winded Name Of A World")
        self.assertEqual(long, "2026-12-24-the-extremely-lo-a3f9")
        self.assertEqual(len(long), 32)
        for title in ("a", "A-", "x" * 64, "The Extremely Lo-ng", "mods", "CON", "../../etc", "a\x00b"):
            n = self.name(title)
            self.assertTrue(self.main.valid_world_name(n), n)
            self.assertNotIn("--", n)

    def test_the_same_name_on_the_same_day_is_never_the_same_folder(self):
        # (the page can't see the disk with the server off: an earlier world's folder may still be there)
        got = {self.main.world_folder("Spring Build", self.at, set()) for _ in range(40)}
        self.assertGreater(len(got), 30)
        tails = iter(["a3f9", "a3f9", "b111"])
        self.assertEqual(self.name("Spring Build", ["2026-12-24-spring-build-a3f9"], lambda n: next(tails)),
                         "2026-12-24-spring-build-b111")
        self.assertIsNone(self.name("x", ["2026-12-24-x-a3f9"]))   # gives up rather than reuse


class CreateWhileOff(Queue):
    def test_a_moderator_creates_with_the_server_off_and_it_is_started_and_queued(self):
        self.fresh()
        code, out = self.as_role("moderator", "POST", "/api/world/create", NEW)
        self.assertEqual(code, 200, out)
        folder = out["created"]
        self.assertRegex(folder, "^" + DAY + r"-spring-build-[0-9a-f]{4}$")
        cfg = self.cfg()
        self.assertEqual(cfg["world"], folder)
        self.assertEqual({k: cfg["worlds"][folder][k] for k in ("title", "new", "prev", "by")},
                         {"title": "Spring Build", "new": True, "prev": "world", "by": self.by(MOD_EMAIL)})
        self.assertEqual(self.did("/start"), 1)
        self.assertEqual(out["queued"]["create"], {"name": folder, "title": "Spring Build", "state": "waiting", "cancel": True})
        self.assertNotIn(self.by(MOD_EMAIL), json.dumps(out))   # who asked is not sent
        self.assertEqual(out["world_title"], "Spring Build")

    def test_a_name_is_needed_and_a_folder_is_never_asked_for(self):
        self.fresh()
        for body in (WORLD, dict(WORLD, title=""), dict(WORLD, title="   ")):
            code, out = self.as_role("moderator", "POST", "/api/world/create", body)
            self.assertEqual((code, out["error"]), (400, "Give the world a name."), body)
        self.assertEqual(self.did("/setMetadata"), 0)

    def test_what_stops_a_start_stops_this_and_nothing_is_saved(self):
        cases = (({"labels": {"mc-budget-lock": "true"}}, 403, "budget"),
                 ({"restoring": True}, 409, "restor"),
                 ({"status": "STOPPING"}, 409, "stopping"))
        for kw, want, word in cases:
            self.fresh(**kw)
            code, out = self.as_role("moderator", "POST", "/api/world/create", NEW)
            self.assertEqual(code, want, out)
            self.assertIn(word, out["error"].lower())
            self.assertEqual((self.did("/setMetadata"), self.did("/start")), (0, 0), kw)
            self.assertNotIn("queued", out)
        # (the hourly cap on starts is for friends; whoever may create worlds is exempt from it, as for START)
        # the owner may start past the budget stop, here as everywhere
        self.fresh(labels={"mc-budget-lock": "true"})
        self.assertEqual(self.as_role("owner", "POST", "/api/world/create", NEW)[0], 200)

    def test_the_role_is_checked_when_asked_and_when_cancelled(self):
        self.fresh()
        code, _ = self.as_role("friend", "POST", "/api/world/create", NEW)
        self.assertEqual((code, self.did("/setMetadata")), (403, 0))
        folder = self.as_role("moderator", "POST", "/api/world/create", NEW)[1]["created"]
        self.assertEqual(self.as_role("friend", "POST", "/api/world/create/cancel", {"name": folder})[0], 403)
        self.assertEqual(self.cfg()["world"], folder)
        self.assertNotIn("queued", self.as_role("friend", "GET", "/api/status")[1])   # not a friend's business

    def test_it_cannot_run_twice(self):
        self.fresh()
        self.assertEqual(self.as_role("moderator", "POST", "/api/world/create", NEW)[0], 200)
        code, out = self.as_role("moderator", "POST", "/api/world/create", NEW)   # a double press, a second tab
        self.assertEqual((code, out["error"]), (409, self.main.TITLE_TAKEN))
        self.assertEqual(len(self.cfg()["worlds"]), 3)
        self.assertEqual(self.did("/start"), 1)

    def test_waiting_then_running_then_gone_when_the_vm_made_it(self):
        self.fresh()
        folder = self.as_role("moderator", "POST", "/api/world/create", NEW)[1]["created"]
        self.assertEqual(self.queued()["create"]["state"], "waiting")
        self.up(rev=3, world="world")                       # up, hasn't read the new settings yet
        self.assertEqual(self.queued()["create"]["state"], "running")
        self.up(world=folder, phase="starting")              # making it: its folder isn't a world yet
        self.assertEqual(self.queued()["create"]["state"], "running")
        self.up(world=folder, worlds=[{"name": folder, "mb": 3, "played": 1, "made": True}])
        self.assertEqual(self.queued(), {})
        # ... and it stays gone when the server is off again (the last report is kept)
        self.api.inst["status"] = "TERMINATED"
        self.main._guest_cache[:] = [0.0, None]
        self.assertEqual(self.queued(), {})

    def test_a_folder_the_vm_did_not_make_is_reported_as_failed_and_can_be_removed(self):
        self.fresh()
        folder = self.as_role("moderator", "POST", "/api/world/create", NEW)[1]["created"]
        # the VM found a world under that name that it didn't make: refused, the old world runs
        self.up(world="world", phase="error", error="world_refused",
                worlds=[{"name": folder, "mb": 900, "played": 5}])
        st = self.as_role("moderator", "GET", "/api/status")[1]
        self.assertEqual(st["queued"]["create"]["state"], "failed")
        self.assertTrue(st["agent_error"].startswith("Spring Build wasn't started"), st["agent_error"])
        self.assertNotIn(folder, st["agent_error"])
        code, out = self.as_role("moderator", "POST", "/api/world/create/cancel", {"name": folder})
        self.assertEqual((code, out["message"]), (200, "Removed. Spring Build won't be made."))
        cfg = self.cfg()
        self.assertEqual((cfg["world"], folder in cfg["worlds"], cfg["delete"]), ("world", False, []))   # the folder is left alone

    def test_cancel_puts_the_earlier_world_back(self):
        self.fresh(config=dict(SECOND, world="second"))
        folder = self.as_role("moderator", "POST", "/api/world/create", NEW)[1]["created"]
        for bad in ("world", "nope", "../x", None):
            self.assertIn(self.as_role("moderator", "POST", "/api/world/create/cancel", {"name": bad})[0], (400, 409))
        code, out = self.as_role("moderator", "POST", "/api/world/create/cancel", {"name": folder})
        self.assertEqual((code, out["message"]), (200, "Cancelled. Spring Build won't be made."))
        cfg = self.cfg()
        self.assertEqual((cfg["world"], sorted(cfg["worlds"])), ("second", ["second", "world"]))
        self.assertEqual(out["queued"], {})
        self.assertEqual(self.did("/stop"), 0)   # nothing is stopped: it turns itself off when nobody joins
        self.assertEqual(self.as_role("moderator", "POST", "/api/world/create/cancel", {"name": folder})[0], 409)

    def test_too_late_to_cancel_once_the_vm_is_on_it(self):
        self.fresh()
        folder = self.as_role("moderator", "POST", "/api/world/create", NEW)[1]["created"]
        for guest in ({"world": folder, "phase": "starting"}, {"rev": 3, "world": "world", "phase": "stopping"}):
            self.up(**guest)
            code, out = self.as_role("moderator", "POST", "/api/world/create/cancel", {"name": folder})
            self.assertEqual(code, 409, guest)
            self.assertIn("already making", out["error"])
        self.up(world=folder, worlds=[{"name": folder, "mb": 3, "played": 1, "made": True}])
        code, out = self.as_role("moderator", "POST", "/api/world/create/cancel", {"name": folder})
        self.assertEqual((code, out["error"]), (409, "That world isn't waiting to be made any more."))
        self.assertIn(folder, self.cfg()["worlds"])

    def test_a_folder_name_from_another_client_keeps_the_old_rule(self):
        self.fresh()   # server off: a moderator can't name a folder (it might be one copied in by hand)
        code, out = self.as_role("moderator", "POST", "/api/world/create", {"name": "copied-in", **WORLD})
        self.assertEqual(code, 409)
        self.assertIn("Start the server first", out["error"])
        self.fresh()
        code, out = self.as_role("owner", "POST", "/api/world/create", {"name": "copied-in", **WORLD})
        self.assertEqual(code, 200)
        self.assertNotIn("new", self.cfg()["worlds"]["copied-in"])   # the owner adopts: no "made by the page" mark
        self.assertNotIn("create", out["queued"])


class ColdStart(Queue):
    """Review of #51: "was it made?" must not live in memory. After a restart of the function
    with the VM off, a world made long ago must not look queued, cancellable or never-made."""

    def test_made_is_written_to_the_settings_when_the_vm_reports_it(self):
        self.fresh()
        folder = self.create()
        self.assertTrue(self.cfg()["worlds"][folder]["new"])
        self.made(folder)
        rev = self.cfg()["rev"]
        self.assertEqual(self.queued(), {})                    # a status check settles it
        w = self.cfg()["worlds"][folder]
        self.assertEqual([k for k in ("new", "prev", "by") if k in w], [])
        self.assertEqual((w["title"], self.cfg()["world"], self.cfg()["rev"]), ("Spring Build", folder, rev + 1))
        self.queued()
        self.assertEqual(self.cfg()["rev"], rev + 1)           # once: later checks write nothing

    def test_after_a_cold_start_a_made_world_is_an_ordinary_world(self):
        self.fresh()
        folder = self.create()
        self.made(folder)
        self.queued()
        self.off()
        self.cold()
        self.assertEqual(self.queued(), {})
        code, out = self.as_role("moderator", "POST", "/api/world/create/cancel", {"name": folder})
        self.assertEqual((code, out["error"]), (409, "That world isn't waiting to be made any more."))
        self.assertIn(folder, self.cfg()["worlds"])
        # deleting it deletes its files, like any world
        self.assertEqual(self.as_role("owner", "POST", "/api/world/switch", {"name": "world"})[0], 200)
        self.off()
        self.cold()
        code, out = self.as_role("owner", "POST", "/api/world/delete", {"name": folder, "confirm": "Spring Build"})
        self.assertEqual((code, self.cfg()["delete"]), (200, [folder]), out)
        self.assertNotIn("never started", out["message"])

    def test_made_but_nobody_saw_it_is_unknown_and_nothing_destructive_guesses(self):
        self.fresh()
        folder = self.create()
        self.off()            # it ran, made the world and stopped while no page was open
        self.cold()
        self.assertEqual(self.queued(), {})                    # not claimed as waiting
        for role in ("moderator", "owner"):
            code, out = self.as_role(role, "POST", "/api/world/create/cancel", {"name": folder})
            self.assertEqual(code, 409, role)
        self.assertEqual(self.cfg()["world"], folder)
        self.assertEqual(self.as_role("owner", "POST", "/api/world/switch", {"name": "world"})[0], 200)
        self.off()
        self.cold()
        code, out = self.as_role("owner", "POST", "/api/world/delete", {"name": folder, "confirm": "Spring Build"})
        self.assertEqual(code, 409, out)
        self.assertIn("Start the server first", out["error"])
        self.assertEqual((folder in self.cfg()["worlds"], self.cfg()["delete"]), (True, []))
        # the next time it is up, its report settles it
        self.made(folder)
        self.queued()
        self.assertNotIn("new", self.cfg()["worlds"][folder])

    def test_a_restore_or_a_stopping_server_does_not_make_it_look_unmade(self):
        self.fresh()
        folder = self.create()
        self.made(folder)       # seen by nobody; the kept report is dropped, as a restore does
        self.main._world_report[0] = None
        self.api.inst["status"] = "STOPPING"
        self.api.guest = None
        self.main._guest_cache[:] = [0.0, None]
        self.assertEqual(self.queued(), {})
        self.assertEqual(self.as_role("moderator", "POST", "/api/world/create/cancel", {"name": folder})[0], 409)

    def test_never_started_or_on_its_first_start_is_still_queued_after_a_cold_start(self):
        self.fresh()
        folder = self.create()
        self.cold()                                             # starting: no report yet
        self.assertEqual(self.queued()["create"]["state"], "waiting")
        self.off(ran=False)                                     # the start never happened
        self.cold()
        self.assertEqual(self.queued()["create"]["state"], "waiting")
        code, out = self.as_role("moderator", "POST", "/api/world/create/cancel", {"name": folder})
        self.assertEqual(code, 200, out)
        self.assertNotIn(folder, self.cfg()["worlds"])

    def test_times_that_are_missing_or_unreadable_prove_nothing(self):
        # (the dangerous direction: a made world read as "not made" and so cancellable)
        for start, stop in ((None, None), ("", ""), ("not a time", "2020-01-01T00:00:00+00:00"),
                            ("2020-01-01T00:00:00+00:00", "not a time"), (None, "2020-01-01T00:00:00+00:00")):
            self.fresh()
            folder = self.create()
            self.api.inst["status"] = "TERMINATED"
            for k, v in (("lastStartTimestamp", start), ("lastStopTimestamp", stop)):
                if v is None:
                    self.api.inst.pop(k, None)
                else:
                    self.api.inst[k] = v
            self.cold()
            self.assertEqual(self.queued(), {}, (start, stop))
            code, out = self.as_role("moderator", "POST", "/api/world/create/cancel", {"name": folder})
            self.assertEqual((code, out["error"]), (409, "Can't tell if this world was made yet. Try again when the server reports in."))
            self.assertEqual(self.as_role("owner", "POST", "/api/world/create/cancel", {"name": folder})[0], 409)
            self.assertIn(folder, self.cfg()["worlds"])
        # the real format, both from before the world was asked for: certainly not made
        self.fresh()
        folder = self.create()
        self.api.inst.update(status="TERMINATED", lastStartTimestamp="2026-12-24T20:22:19.790-08:00",
                             lastStopTimestamp="2026-12-24T20:19:00.248-08:00")
        w = self.cfg()
        w["worlds"][folder]["created"] = int(time.time()) + 10**8   # asked for after those
        self.api.inst["metadata"]["items"] = [i if i["key"] != "mc-config" else {"key": "mc-config", "value": json.dumps(w)}
                                              for i in self.api.inst["metadata"]["items"]]
        self.cold()
        self.assertEqual(self.queued()["create"]["state"], "waiting")

    def test_a_running_vm_whose_agent_went_quiet_proves_nothing(self):
        # Asked for while the server was already running; the agent made it, then stopped
        # reporting, and nobody had the page open while its "made" report was current.
        self.fresh(status="RUNNING")
        self.up(world="world")
        folder = self.create()
        self.assertEqual(self.queued()["create"]["state"], "running")
        self.up(world=folder, at=int(time.time()) - 400,
                worlds=[{"name": folder, "mb": 3, "played": 1, "made": True}])   # its last word, 400 s ago
        self.cold()
        self.assertEqual(self.queued(), {})
        code, out = self.as_role("moderator", "POST", "/api/world/create/cancel", {"name": folder})
        self.assertEqual((code, out["error"]), (409, "Can't tell if this world was made yet. Try again when the server reports in."))
        self.assertIn(folder, self.cfg()["worlds"])
        # the same on its first run since the world was asked for, once the agent has spoken on that run
        self.fresh()
        folder = self.create()
        self.api.inst.update(status="RUNNING", lastStartTimestamp="2999-01-01T00:00:00+00:00")
        self.api.guest = {"at": 32503683600, "rev": 9, "world": folder, "phase": "idle", "worlds": [], "others": []}   # 3000-01-01: after that start
        self.main._guest_cache[:] = [0.0, None]
        real = time.time
        try:
            self.main.time.time = lambda: 32503683600 + 400
            self.assertEqual(self.queued(), {})
            self.assertEqual(self.as_role("moderator", "POST", "/api/world/create/cancel", {"name": folder})[0], 409)
        finally:
            self.main.time.time = real
        self.assertIn(folder, self.cfg()["worlds"])

    def test_a_report_that_cannot_be_read_is_not_no_report_yet(self):
        # Asked for hours ago with the server off; the VM has been up ever since and the world
        # is played. Nobody had the page open while "made" was reported; now the read fails.
        hours = 6 * 3600
        for read, ago in (("failed", hours), ("garbage", hours), ("absent", hours), ("failed", 30), ("garbage", 30)):
            self.fresh()
            folder = self.create()
            self.booted(ago=ago, read=read, asked=time.time() - ago - 30)
            self.assertEqual(self.queued("owner"), {}, (read, ago))
            for role in ("moderator", "owner"):
                code, out = self.as_role(role, "POST", "/api/world/create/cancel", {"name": folder})
                self.assertEqual((code, out["error"]), (409, "Can't tell if this world was made yet. Try again when the server reports in."), (read, ago))
            self.assertEqual(self.cfg()["world"], folder)

    def test_only_a_vm_that_has_just_come_up_and_written_nothing_is_still_starting(self):
        self.fresh()
        folder = self.create()
        self.booted(ago=30, read="absent", asked=time.time() - 60)
        q = self.queued()["create"]
        self.assertEqual((q["state"], q["cancel"]), ("waiting", True))
        self.assertEqual(self.as_role("moderator", "POST", "/api/world/create/cancel", {"name": folder})[0], 200)

    def test_a_recreated_name_never_lands_on_the_earlier_folder(self):
        self.fresh()
        first = self.create()
        self.assertEqual(self.as_role("moderator", "POST", "/api/world/create/cancel", {"name": first})[0], 200)
        self.cold()             # nothing remembered, the disk not visible
        second = self.create()
        self.assertNotEqual(first, second)

    def test_a_folder_that_is_not_the_pages_is_left_alone_on_delete(self):
        self.fresh()
        folder = self.create()
        self.assertEqual(self.as_role("owner", "POST", "/api/world/switch", {"name": "world"})[0], 200)
        self.up(world="world", worlds=[{"name": folder, "mb": 900, "played": 5}])   # somebody's world, not made by the agent
        code, out = self.as_role("owner", "POST", "/api/world/delete", {"name": folder, "confirm": "Spring Build"})
        self.assertEqual(code, 200, out)
        self.assertIn("wasn't made by this page, so it was left alone", out["message"])
        self.assertEqual((folder in self.cfg()["worlds"], self.cfg()["delete"]), (False, []))


class Authors(Queue):
    """A queued request belongs to whoever asked: they or the owner cancel it, and it is dropped
    if they lose their role before the VM gets it."""
    MOD2 = "mod2@example.org"
    env = dict(Queue.env, MODERATOR_EMAILS=MOD_EMAIL + "," + MOD2)

    def mod2(self, method, path, body=None):
        return self.call(method, path, KEY, self.MOD2, body)

    def test_only_the_author_or_the_owner_cancels_a_world(self):
        self.fresh()
        folder = self.create()
        st = self.mod2("GET", "/api/status")[1]
        self.assertEqual(st["queued"]["create"]["cancel"], False)     # seen, without a CANCEL
        code, out = self.mod2("POST", "/api/world/create/cancel", {"name": folder})
        self.assertEqual((code, out["error"]), (403, "Only whoever asked for that world, or the owner, can cancel it."))
        self.assertIn(folder, self.cfg()["worlds"])
        self.assertEqual(self.queued("owner")["create"]["cancel"], True)
        self.assertEqual(self.as_role("owner", "POST", "/api/world/create/cancel", {"name": folder})[0], 200)
        folder = self.create()
        self.assertEqual(self.as_role("moderator", "POST", "/api/world/create/cancel", {"name": folder})[0], 200)
        folder = self.create("owner")
        self.assertEqual(self.as_role("moderator", "POST", "/api/world/create/cancel", {"name": folder})[0], 403)

    def test_only_the_author_or_the_owner_cancels_a_download(self):
        self.fresh()
        eid = self.as_role("moderator", "POST", "/api/backups/export", {})[1]["export"]["id"]
        self.assertEqual(self.mod2("GET", "/api/status")[1]["queued"]["export"]["cancel"], False)
        self.assertEqual(self.mod2("POST", "/api/backups/export/cancel", {"id": eid})[0], 403)
        self.assertIn('"url"', self.items()["mc-export"])
        self.assertEqual(self.as_role("owner", "POST", "/api/backups/export/cancel", {"id": eid})[0], 200)

    def test_removing_a_moderator_drops_what_they_queued(self):
        self.fresh()
        added = "added@example.org"
        self.assertEqual(self.as_role("owner", "POST", "/api/roles", {"action": "add", "email": added})[0], 200)
        code, out = self.call("POST", "/api/world/create", KEY, added, NEW)
        self.assertEqual(code, 200, out)
        folder = out["created"]
        self.api.inst["status"] = "TERMINATED"        # (so a download can be queued behind it)
        self.assertEqual(self.call("POST", "/api/backups/export", KEY, added, {})[0], 200)
        code, out = self.as_role("owner", "POST", "/api/roles", {"action": "remove", "email": added})
        self.assertEqual(code, 200, out)
        cfg = self.cfg()
        self.assertEqual((cfg["world"], folder in cfg["worlds"]), ("world", False))
        self.assertNotIn('"url"', self.items()["mc-export"])
        self.assertEqual(out["queued"], {"dropped": [
            {"kind": "create", "title": "Spring Build", "why": "its author is no longer a moderator"},
            {"kind": "export", "title": "Spring Build", "why": "its author is no longer a moderator"}]})
        self.assertNotIn("dropped", json.dumps(self.as_role("friend", "GET", "/api/status")[1]))

    def test_a_moderator_taken_out_of_tfvars_is_caught_at_the_next_status_check(self):
        self.fresh()
        folder = self.create()
        self.cold(MODERATOR_EMAILS=self.MOD2)          # applied without the author
        st = self.as_role("owner", "GET", "/api/status")[1]
        self.assertEqual(st["queued"], {"dropped": [{"kind": "create", "title": "Spring Build",
                                                     "why": "its author is no longer a moderator"}]})
        self.assertEqual((self.cfg()["world"], folder in self.cfg()["worlds"]), ("world", False))

    def test_a_new_start_link_keeps_the_queue_and_its_author(self):
        self.fresh()
        folder = self.create()
        self.cold(START_TOKEN="another-link")
        st = self.call("GET", "/api/status", "another-link", MOD_EMAIL)[1]
        self.assertEqual((st["queued"]["create"]["name"], st["queued"]["create"]["cancel"]), (folder, True))
        self.assertNotIn("dropped", st["queued"])
        self.assertNotEqual(self.mod2("GET", "/api/status")[0], 200)   # (the old link opens nothing)
        self.assertEqual(self.call("POST", "/api/world/create/cancel", "another-link", MOD_EMAIL, {"name": folder})[0], 200)

    def test_never_dropped_without_proof_that_it_was_not_made(self):
        # The author is gone from the list. Whatever the VM's report looks like, short of proof
        # (off since before it was asked for, not booted yet, or a current report without it),
        # the world stays: it may be a made, played world.
        hours = 6 * 3600
        for read, ago in (("failed", hours), ("garbage", hours), ("absent", hours), ("failed", 30), ("absent", 30)):
            self.fresh()
            folder = self.create()
            self.booted(ago=ago, read=read, asked=time.time() - ago - 30)
            api = self.main._api
            self.cold(MODERATOR_EMAILS=self.MOD2)
            self.main._api = api
            st = self.as_role("owner", "GET", "/api/status")[1]
            self.assertNotIn("dropped", st["queued"], (read, ago))
            self.assertEqual((self.cfg()["world"], folder in self.cfg()["worlds"]), (folder, True), (read, ago))
        # proof: the VM is still being provisioned for the first time since it was asked for
        self.fresh()
        folder = self.create()
        self.assertEqual(self.api.inst["status"], "PROVISIONING")
        self.cold(MODERATOR_EMAILS=self.MOD2)
        self.assertIn("dropped", self.as_role("owner", "GET", "/api/status")[1]["queued"])
        self.assertNotIn(folder, self.cfg()["worlds"])

    def test_not_dropped_once_the_vm_has_it_and_never_for_someone_still_on_the_list(self):
        self.fresh()
        folder = self.create()
        self.queued("owner")
        self.assertIn(folder, self.cfg()["worlds"])     # the author is still a moderator
        self.up(world=folder, phase="starting")         # the VM is making it
        self.cold(MODERATOR_EMAILS=self.MOD2)
        self.assertNotIn("dropped", self.queued("owner"))
        self.assertIn(folder, self.cfg()["worlds"])

    def test_the_agent_ignores_who_asked(self):
        from helpers import load_agent
        self.fresh()
        self.as_role("moderator", "POST", "/api/backups/export", {})
        got = load_agent().parse_export(self.items()["mc-export"])
        self.assertEqual(sorted(got), ["id", "max_bytes", "url", "world"])

    def test_cancel_says_so_when_the_vm_took_the_download_in_the_meantime(self):
        self.fresh()
        eid = self.as_role("owner", "POST", "/api/backups/export", {})[1]["export"]["id"]
        self.up()
        strip = self.main._strip_export

        def racing(inst, q):
            strip(inst, q)
            self.up(export={"id": eid, "state": "zipping"})
        self.main._strip_export = racing
        code, out = self.as_role("owner", "POST", "/api/backups/export/cancel", {"id": eid})
        self.assertEqual((code, out["error"]), (409, "Too late: the server had already started on that download."))


class Names(Queue):
    """A world is known by its display name, so each world has its own."""

    def test_lookalikes_count_as_the_same_name(self):
        k = load_main().title_key
        same = [("Spring Build", "\uff33\uff50\uff52\uff49\uff4e\uff47 Build"),   # fullwidth letters
                ("fire", "\ufb01re"), ("Stra\u00dfe", "STRASSE"), (" A  b ", "a\u00a0B"), ("Caf\u00e9", "Cafe\u0301"),
                ("x\u00b2", "X2")]
        for a, b in same:
            self.assertEqual(k(a), k(b), (a, b))
        self.assertNotEqual(k("Spring"), k("Sprang"))
        self.fresh()
        code, out = self.as_role("owner", "POST", "/api/world/create", dict(WORLD, title="\uff37\uff4f\uff52\uff4c\uff44"))
        self.assertEqual((code, out["error"]), (409, self.main.TITLE_TAKEN))
        # ... and typing the plain letters confirms a delete of a world named in the other form
        cfg = json.loads(json.dumps(SECOND))
        cfg["worlds"]["second"]["title"] = "\uff29ce Run"
        self.fresh(config=cfg)
        self.assertEqual(self.as_role("owner", "POST", "/api/world/delete", {"name": "second", "confirm": "ice run"})[0], 200)

    def test_create_refuses_a_name_that_is_taken(self):
        for title in ("World", " world ", "SECOND", "second"):
            self.fresh()
            code, out = self.as_role("owner", "POST", "/api/world/create", dict(WORLD, title=title))
            self.assertEqual((code, out["error"]), (409, "Another world is already called that. Pick a different name."), title)
            self.assertEqual(self.did("/setMetadata"), 0)

    def test_rename_refuses_a_name_that_is_taken_but_not_its_own(self):
        self.fresh()
        code, out = self.as_role("moderator", "POST", "/api/world/rename", {"name": "second", "title": "WORLD"})
        self.assertEqual((code, out["error"]), (409, self.main.TITLE_TAKEN))
        code, out = self.as_role("moderator", "POST", "/api/world/rename", {"name": "second", "title": ""})
        self.assertEqual(code, 200)                                  # back to its own default
        self.assertEqual(self.as_role("moderator", "POST", "/api/world/rename", {"name": "second", "title": "Ice  Run"})[0], 200)
        self.assertEqual(self.as_role("moderator", "POST", "/api/world/rename", {"name": "second", "title": "ice run"})[0], 200)
        self.assertEqual(self.as_role("moderator", "POST", "/api/world/rename", {"name": "world", "title": "Ice Run"})[0], 409)
        # ... and a world can't take another's default name by clearing its own
        self.assertEqual(self.as_role("moderator", "POST", "/api/world/rename", {"name": "world", "title": "Second"})[0], 200)
        self.assertEqual(self.as_role("moderator", "POST", "/api/world/rename", {"name": "second", "title": ""})[0], 409)

    def test_delete_is_confirmed_with_the_name_not_the_folder(self):
        cfg = json.loads(json.dumps(SECOND))
        cfg["worlds"]["second"]["title"] = "Ice Run"
        for typed, want in (("second", 400), ("Ice", 400), ("Ice Run\n", 400), (None, 400), ("Ice Run", 200), ("ice run", 200)):
            self.fresh(config=cfg)
            code, out = self.as_role("owner", "POST", "/api/world/delete", {"name": "second", "confirm": typed})
            self.assertEqual(code, want, (typed, out))
            self.assertEqual(self.cfg()["delete"], ["second"] if want == 200 else [])

    def test_restore_is_confirmed_with_the_current_worlds_name(self):
        cfg = json.loads(json.dumps(SECOND))
        cfg["worlds"]["world"]["title"] = "Home"
        name = None
        for typed, want in (("world", 400), ("Home", 200)):
            self.fresh(config=cfg)
            name = name or self.main.backups.snap_name("shutdown", int(time.time()))
            self.main.call_backup = lambda action, timeout=30, **args: {"ok": True, "backups": [], "name": "x"}
            code, out = self.as_role("owner", "POST", "/api/backups/restore", {"name": name, "confirm": typed})
            self.assertEqual(code, want, (typed, out))

    def test_a_world_that_was_never_made_is_removed_without_deleting_any_folder(self):
        self.fresh()
        folder = self.as_role("moderator", "POST", "/api/world/create", NEW)[1]["created"]
        self.assertEqual(self.as_role("owner", "POST", "/api/world/switch", {"name": "world"})[0], 200)
        # up, but its report can't be read: nobody knows, so nothing is deleted or dropped on a guess
        self.booted(read="failed")
        code, out = self.as_role("owner", "POST", "/api/world/delete", {"name": folder, "confirm": "Spring Build"})
        self.assertEqual(code, 409, out)
        self.up(world="world")                           # up: it reports no such world
        code, out = self.as_role("owner", "POST", "/api/world/delete", {"name": folder, "confirm": "Spring Build"})
        self.assertEqual(code, 200, out)
        self.assertIn("never started", out["message"])
        cfg = self.cfg()
        self.assertEqual((folder in cfg["worlds"], cfg["delete"]), (False, []))   # nothing on the disk is touched under that name

    def test_no_message_names_a_folder(self):
        self.fresh()
        folder = self.as_role("moderator", "POST", "/api/world/create", NEW)[1]["created"]
        st = self.as_role("moderator", "GET", "/api/status")[1]
        said = json.dumps([st.get("message"), st.get("agent_error"), st["world_title"]])
        self.assertNotIn(folder, said)


class DownloadWhileOff(Queue):
    def ask(self, role="owner"):
        return self.as_role(role, "POST", "/api/backups/export", {})

    def test_the_server_is_started_and_the_request_waits_for_it(self):
        self.fresh()
        code, out = self.ask()
        self.assertEqual((code, out["queued"], out["export"]["state"]), (200, True, "queued"), out)
        self.assertEqual(out["message"], "Queued: the download of World starts when the server is up. Starting the server.")
        self.assertEqual(self.did("/start"), 1)
        req = json.loads(self.items()["mc-export"])
        self.assertEqual((req["id"], req["world"]), (out["export"]["id"], "world"))
        self.assertTrue(req["url"].startswith("https://storage.googleapis.com/"))
        self.assertEqual(self.queued("owner")["export"], {"id": req["id"], "title": "World", "state": "waiting", "cancel": True})
        self.assertEqual(req["by"], self.by(test_roles.OWNER_EMAIL))
        self.assertNotIn("queued", self.as_role("friend", "GET", "/api/status")[1])

    def test_one_at_a_time_and_gone_once_the_vm_has_it(self):
        self.fresh()
        first = self.ask()[1]["export"]["id"]
        code, out = self.ask()
        self.assertEqual((code, out["error"]), (409, "A download is already queued. It starts when the server is up."))
        self.assertEqual(json.loads(self.items()["mc-export"])["id"], first)
        self.up()
        self.assertEqual(self.queued("owner")["export"]["state"], "running")
        self.up(export={"id": first, "state": "zipping"})
        st = self.as_role("owner", "GET", "/api/status")[1]
        self.assertEqual((st["queued"], st["export"]), ({}, {"id": first, "state": "zipping"}))

    def test_what_stops_a_start_stops_this_and_it_does_not_count(self):
        for kw, role, want in (({"restoring": True}, "owner", 409), ({"status": "STOPPING"}, "owner", 409),
                               ({"labels": {"mc-budget-lock": "true"}}, "moderator", 403)):
            self.fresh(**kw)
            code, out = self.ask(role)
            self.assertEqual((code, self.did("/setMetadata"), self.did("/start")), (want, 0, 0), out)
            self.assertFalse(any(self.main._export_starts.values()), kw)   # a refusal isn't counted against the hour
        self.fresh(labels={"mc-budget-lock": "true"})   # the owner may start past the budget stop, here as everywhere
        self.assertEqual(self.ask("owner")[0], 200)
        self.fresh()
        self.assertEqual((self.ask("friend")[0], self.did("/setMetadata")), (403, 0))

    def test_the_hourly_limit_counts_a_queued_request(self):
        self.fresh()
        for i in range(self.main.EXPORTS_PER_HOUR):
            self.assertEqual(self.ask()[0], 200, i)
            self.assertEqual(self.as_role("owner", "POST", "/api/backups/export/cancel",
                                          {"id": json.loads(self.items()["mc-export"])["id"]})[0], 200)
        code, out = self.ask()
        self.assertEqual(code, 429, out)

    def test_cancel_takes_the_upload_link_away(self):
        self.fresh()
        eid = self.ask()[1]["export"]["id"]
        self.assertEqual(self.as_role("friend", "POST", "/api/backups/export/cancel", {"id": eid})[0], 403)
        self.assertEqual(self.as_role("owner", "POST", "/api/backups/export/cancel", {"id": "0" * 16})[0], 409)
        code, out = self.as_role("owner", "POST", "/api/backups/export/cancel", {"id": eid})
        self.assertEqual((code, out["message"]), (200, "Cancelled. Nothing will be zipped."))
        self.assertNotIn("url", self.items()["mc-export"])
        self.assertEqual(self.queued("owner"), {})
        self.assertEqual(self.as_role("owner", "POST", "/api/backups/export/cancel", {"id": eid})[0], 409)
        # the VM's agent has nothing to run: it needs the link
        from helpers import load_agent
        self.assertIsNone(load_agent().parse_export(self.items()["mc-export"]))

    def test_too_late_to_cancel_once_the_vm_has_it_and_it_expires_with_its_link(self):
        self.fresh()
        eid = self.ask()[1]["export"]["id"]
        self.up(export={"id": eid, "state": "zipping"})
        self.assertEqual(self.as_role("owner", "POST", "/api/backups/export/cancel", {"id": eid})[0], 409)
        self.fresh()
        eid = self.ask()[1]["export"]["id"]
        real = time.time
        try:
            self.main.time.time = lambda: real() + self.main.EXPORT_PUT_SECONDS + 1
            self.assertEqual(self.queued("owner"), {})
        finally:
            self.main.time.time = real


class WhoseDrafts(Queue):
    """The status names the signed-in person with an opaque id (for drafts kept in the browser)."""

    def test_an_id_that_says_nothing_and_differs_between_people(self):
        self.fresh()
        owner = self.as_role("owner", "GET", "/api/status")[1]["me"]
        mod = self.as_role("moderator", "GET", "/api/status")[1]["me"]
        self.assertRegex(owner, r"^[0-9a-f]{16}$")
        self.assertNotEqual(owner, mod)
        self.assertEqual(mod, self.as_role("moderator", "GET", "/api/status")[1]["me"])
        for secret in (KEY, MOD_EMAIL, MOD_EMAIL.split("@")[0]):
            self.assertNotIn(secret, mod)
        self.assertNotIn("me", self.as_role("friend", "GET", "/api/status")[1])
        self.assertNotIn("me", self.as_role("moderator", "POST", "/api/world/rename", {"name": "second", "title": "X"})[1])


class Agent(unittest.TestCase):
    def setUp(self):
        import os
        import tempfile
        from helpers import load_agent
        self.os, self.a = os, load_agent()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = self.a.DATA = self.tmp.name

    def folder(self, name, level=False, marker=False):
        p = self.os.path.join(self.data, name)
        self.os.makedirs(p)
        for f, want in (("level.dat", level), (self.a.MARKER, marker)):
            if want:
                open(self.os.path.join(p, f), "w").close()

    def test_a_page_made_world_only_ever_uses_a_folder_the_agent_made(self):
        self.folder("copied", level=True)               # a world somebody copied onto the disk
        self.folder("ours", level=True, marker=True)    # made by the agent on an earlier start
        self.folder("half", marker=True)                # made by the agent, first start interrupted
        self.folder("modstuff")
        t = self.a.usable_target
        self.assertEqual([t("brand-new", new=True), t("ours", new=True), t("half", new=True)], [True, True, True])
        self.assertEqual([t("copied", new=True), t("modstuff", new=True)], [False, False])
        self.assertTrue(t("copied"))                    # a world in the settings without the mark: as before

    def test_refused_falls_back_and_the_report_says_which_folders_are_its_own(self):
        self.folder("copied", level=True)
        self.folder("world", level=True, marker=True)
        w = {"seed": "", "mode": "survival", "difficulty": "normal", "level_type": "normal", "hardcore": False, "created": 0}
        cfg = {"world": "copied", "worlds": {"copied": dict(w, new=True), "world": w}, "players": [], "delete": [], "rev": 4}
        self.assertEqual(self.a.choose_world(cfg, "world"), "world")
        cfg["worlds"]["copied"] = w                      # adopted by the owner (no mark): used
        self.assertEqual(self.a.choose_world(cfg, "world"), "copied")
        made = {x["name"]: x["made"] for x in self.a.scan_worlds(self.data)}
        self.assertEqual(made, {"copied": False, "world": True})

    def test_both_sides_keep_the_mark(self):
        main = load_main()
        w = {"seed": "", "mode": "survival", "difficulty": "normal", "level_type": "normal", "hardcore": False,
             "created": 5, "title": "Spring Build", "new": True, "prev": "world"}
        self.assertEqual(main.clean_world(w), w)
        self.assertEqual(self.a.clean_world(w), {k: v for k, v in w.items() if k != "prev"})
        for bad in ("yes", 1, None, False):
            self.assertNotIn("new", main.clean_world(dict(w, new=bad)))
            self.assertNotIn("new", self.a.clean_world(dict(w, new=bad)))
        self.assertNotIn("prev", main.clean_world(dict(w, prev="../x")))
        self.assertNotIn("prev", main.clean_world({k: v for k, v in w.items() if k != "new"}))

    def test_a_queued_zip_waits_until_minecraft_is_up_and_runs_once(self):
        with open(self.os.path.join(self.os.path.dirname(self.a.__file__), "mc-agent.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertIn('if exp and exp["id"] != last_export and not starting and not (exporting and exporting.is_alive()):', src)
        self.assertIn('last_export = exp["id"]  # one at a time; never the same one twice', src)


class Preview(unittest.TestCase):
    """scripts/preview.py: the page on this machine with the cloud faked, for clicking through a change.
    (Read here, not imported: it loads the page handler with its own stubs. It is run by hand.)"""

    def test_local_only_and_no_secrets(self):
        import os
        import py_compile
        from helpers import ROOT
        path = os.path.join(ROOT, "scripts", "preview.py")
        py_compile.compile(path, doraise=True)
        with open(path, encoding="utf-8") as f:
            src = f.read()
        self.assertIn('ThreadingHTTPServer(("127.0.0.1", PORT), Handler)', src)   # this machine only
        self.assertNotRegex(src, r"https?://(?!localhost|backup\.invalid)")       # nowhere else to go
        self.assertIn("KEY = helpers.PAGE_KEY", src)                              # the tests' made-up key
        self.assertNotRegex(src, r"(?i)requests\.|urllib\.request|subprocess|gcloud")
        self.assertIn("from helpers import FakeCompute, FakeRequest, load_main", src)   # the cloud is the tests' fake
        self.assertIn("main._fetch_session_key = lambda: b\"preview-", src)              # a made-up session key, never Secret Manager


if __name__ == "__main__":
    unittest.main()
