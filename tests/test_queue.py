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

    def fresh(self, status="TERMINATED", labels=None, guest=None, config=None, restoring=False):
        self.main = load_main(**self.env)
        self.main.ping_cached = lambda host, port: None
        self.main.call_backup = lambda action, timeout=30, **args: {"ok": True, "backups": []}
        self.main.kick_backup = lambda: None
        self.main.sign_blob = lambda payload: b"\x01"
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
        self.api.inst["status"] = "RUNNING"
        c = self.cfg()
        self.api.guest = dict({"at": int(time.time()), "rev": c["rev"], "world": c["world"], "phase": "idle",
                               "worlds": [], "others": []}, **guest)
        self.main._guest_cache[:] = [0.0, None]

    def queued(self, role="moderator"):
        return self.as_role(role, "GET", "/api/status")[1].get("queued")


class FolderNames(unittest.TestCase):
    def setUp(self):
        self.main = load_main()
        self.at = 1798070400  # 2026-12-24

    def name(self, title, taken=()):
        return self.main.world_folder(title, self.at, set(taken))

    def test_the_date_and_the_name_in_plain_letters(self):
        self.assertEqual(self.name("Spring Build"), "2026-12-24-spring-build")
        self.assertEqual(self.name("  Caf\u00e9 -- du_Monde!! "), "2026-12-24-cafe-du-monde")
        for title in ("\U0001f332\U0001f332", "\u4e16\u754c", "---"):
            self.assertEqual(self.name(title), "2026-12-24-world", title)   # nothing usable in it

    def test_fits_in_32_and_is_always_a_valid_name(self):
        long = self.name("The Extremely Long Winded Name Of A World")
        self.assertEqual(long, "2026-12-24-the-extremely-long-wi")
        self.assertEqual(len(long), 32)
        for title in ("a", "A-", "x" * 64, "The Extremely Long Winded-", "mods", "CON"):
            n = self.name(title)
            self.assertTrue(self.main.valid_world_name(n), n)
            self.assertFalse(n.endswith("-"), n)

    def test_a_taken_name_gets_a_number_and_never_the_same_folder(self):
        first = "2026-12-24-spring-build"
        self.assertEqual(self.name("Spring Build", [first]), first + "-2")
        self.assertEqual(self.name("Spring Build", [first, first + "-2"]), first + "-3")
        long = "2026-12-24-the-extremely-long-wi"
        self.assertEqual(self.name("The Extremely Long Winded Name", [long]), "2026-12-24-the-extremely-long-2")
        self.assertIsNone(self.name("x", ["2026-12-24-x"] + [f"2026-12-24-x-{n}" for n in range(2, 100)]))


class CreateWhileOff(Queue):
    def test_a_moderator_creates_with_the_server_off_and_it_is_started_and_queued(self):
        self.fresh()
        code, out = self.as_role("moderator", "POST", "/api/world/create", NEW)
        self.assertEqual(code, 200, out)
        folder = out["created"]
        self.assertEqual(folder, DAY + "-spring-build")
        cfg = self.cfg()
        self.assertEqual(cfg["world"], folder)
        self.assertEqual({k: cfg["worlds"][folder][k] for k in ("title", "new", "prev")},
                         {"title": "Spring Build", "new": True, "prev": "world"})
        self.assertEqual(self.did("/start"), 1)
        self.assertEqual(out["queued"]["create"], {"name": folder, "title": "Spring Build", "state": "waiting"})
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

    def test_the_folder_avoids_everything_known_to_be_on_the_disk(self):
        first = DAY + "-spring-build"
        taken_cfg = dict(SECOND, delete=[first])
        self.fresh(config=taken_cfg)                                    # still being deleted
        self.assertEqual(self.as_role("moderator", "POST", "/api/world/create", NEW)[1]["created"], first + "-2")
        self.fresh()                                                    # in the VM's last report, kept while it is off
        self.main._world_report[0] = {"at": 5, "worlds": [{"name": first, "mb": 1, "played": 1, "made": False}],
                                      "disk": None, "others": [first + "-2"]}
        self.assertEqual(self.as_role("moderator", "POST", "/api/world/create", NEW)[1]["created"], first + "-3")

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


class Names(Queue):
    """A world is known by its display name, so each world has its own."""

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
        self.assertEqual(self.queued("owner")["export"], {"id": req["id"], "title": "World", "state": "waiting"})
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
        self.assertIn("from helpers import FakeCompute, FakeRequest, id_token, load_main", src)   # the cloud is the tests' fake


if __name__ == "__main__":
    unittest.main()
