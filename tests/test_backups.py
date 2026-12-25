"""Backups: the rules (functions/backups.py), the page's owner-only endpoints, the backup
function (snapshot when changed, prune, restore) and the agent's side (change marker,
!backup in chat, the world .zip). Every Google API is faked; nothing leaves the machine."""

import copy
import json
import os
import tempfile
import time
import unittest
import zipfile
from datetime import datetime, timezone

from helpers import FakeCompute, FakeRequest, id_token, load_agent, load_main

from helpers import FRIEND, OWNER  # the same key; OWNER is also signed in as the owner (helpers.Caller)
DISK = "https://compute.googleapis.com/compute/v1/projects/test-project/zones/test-zone/disks/minecraft-world"
SNAPS = "https://compute.googleapis.com/compute/v1/projects/test-project/global/snapshots"
NOW = 1_800_000_000  # a fixed "now" for the rules
HOUR, DAY = 3600, 86400


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def call(main, method, path, key=None, body=None, signed_in=True):
    """One request. OWNER comes with a valid owner Google sign-in unless signed_in is False."""
    gtoken = id_token() if key is OWNER and signed_in else None
    out, code, headers = main.page(FakeRequest(method, path, key, body, gtoken=gtoken))
    out = json.loads(out)
    if isinstance(out, dict):
        out.pop("signin", None)
    return code, out


def snap(b, at, reason="hourly", chg=0, live=True, ready=True, restore=None, restore_at=0, world="world"):
    labels = {"mc-backup": "world", "mc-reason": reason, "mc-chg": str(chg), "mc-live": "1" if live else "0",
              "mc-world": world}
    if restore:
        labels.update({"mc-restore": restore, "mc-restore-at": str(restore_at)})
    name = b.snap_name(reason, at)
    return {"name": name, "labels": labels, "labelFingerprint": "sf", "sourceDisk": DISK,
            "creationTimestamp": iso(at), "status": "READY" if ready else "UPLOADING",
            "storageBytes": "250000000", "diskSizeGb": "20", "selfLink": f"{SNAPS}/{name}"}


class Rules(unittest.TestCase):
    def setUp(self):
        self.b = load_main().backups
        self.suffix = "/zones/test-zone/disks/minecraft-world"

    def clean(self, *raw):
        return [self.b.clean_snapshot(r, self.suffix) for r in raw]

    def test_names_and_reasons(self):
        for reason in self.b.REASONS:
            name = self.b.snap_name(reason, NOW)
            self.assertTrue(self.b.SNAP_RE.fullmatch(name), name)
            self.assertLessEqual(len(name), 63)
            self.assertEqual(self.clean(snap(self.b, NOW, reason))[0]["reason"], reason)
        for bad in ("mc-world-20270115-080000-hourly\n", "mc-world-20270115-080000-evil", "other-snapshot",
                    "mc-world-20270115-080000-hourly/../x", "MC-WORLD-20270115-080000-hourly"):
            self.assertFalse(self.b.SNAP_RE.fullmatch(bad), bad)

    def test_only_our_snapshots_of_this_disk_count(self):
        ok = snap(self.b, NOW)
        self.assertIsNotNone(self.clean(ok)[0])
        self.assertIsNone(self.clean(dict(ok, labels={"mc-backup": "other"}))[0])
        self.assertIsNone(self.clean(dict(ok, sourceDisk=DISK.replace("minecraft-world", "someone-elses")))[0])
        self.assertIsNone(self.clean(dict(ok, name="daily-20270101"))[0])
        self.assertIsNone(self.clean("nope")[0])
        odd = self.clean(dict(ok, labels=dict(ok["labels"], **{"mc-chg": "x", "mc-world": "Bad World", "mc-restore": "?"})))[0]
        self.assertEqual((odd["chg"], odd["world"], odd["restore"]), (0, None, None))

    def test_hourly_only_when_changed_and_an_hour_apart(self):
        due, marker = self.b.due, {"at": NOW, "chg": NOW - 60, "req": 0}
        self.assertEqual(due(NOW, True, marker, 0, [], HOUR, 600), "hourly")           # first ever
        old = self.clean(snap(self.b, NOW - 2 * HOUR, chg=NOW - 3 * HOUR))
        self.assertEqual(due(NOW, True, marker, 0, old, HOUR, 600), "hourly")
        recent = self.clean(snap(self.b, NOW - 1800, chg=NOW - 3 * HOUR))
        self.assertIsNone(due(NOW, True, marker, 0, recent, HOUR, 600))                # < 1 h since the last
        same = self.clean(snap(self.b, NOW - 2 * HOUR, chg=NOW - 60))
        self.assertIsNone(due(NOW, True, marker, 0, same, HOUR, 600))                  # nothing changed
        self.assertIsNone(due(NOW, True, None, NOW, old, HOUR, 600))                   # no fresh report: no guess

    def test_shutdown_backup_once_if_changed(self):
        due = self.b.due
        live = self.clean(snap(self.b, NOW - 600, chg=NOW - 700, live=True))
        self.assertEqual(due(NOW, False, None, NOW - 700, live, HOUR, 600), "shutdown")  # live one isn't exact
        off = self.clean(snap(self.b, NOW - 300, "shutdown", chg=NOW - 700, live=False))
        self.assertIsNone(due(NOW, False, None, NOW - 700, off, HOUR, 600))
        self.assertIsNone(due(NOW, False, None, 0, [], HOUR, 600))                       # never changed

    def test_chat_request_is_honoured_once_and_rate_limited(self):
        due, marker = self.b.due, {"at": NOW, "chg": NOW - 30, "req": NOW - 30}
        recent = self.clean(snap(self.b, NOW - 900, chg=NOW - 1000))
        self.assertEqual(due(NOW, True, marker, 0, recent, HOUR, 600), "chat")
        done = recent + self.clean(snap(self.b, NOW - 10, "chat", chg=NOW - 30))
        self.assertIsNone(due(NOW, True, marker, 0, done, HOUR, 600))
        again = dict(marker, req=NOW - 5)                                              # asked again 5 s later
        self.assertIsNone(due(NOW, True, again, 0, done, HOUR, 600))
        self.assertIsNone(due(NOW, True, dict(marker, req=NOW - 2 * HOUR), 0, recent, HOUR, 600))  # stale request

    def test_page_requests(self):
        w = self.b.worth_taking
        snaps = self.clean(snap(self.b, NOW - 100, chg=500, live=True), snap(self.b, NOW - 900, "shutdown", chg=400, live=False))
        self.assertTrue(w("manual", 0, True, snaps))
        self.assertTrue(w("pre-delete", 0, False, []))             # no backup at all yet: always take one
        self.assertFalse(w("pre-switch", 500, True, snaps))
        self.assertTrue(w("pre-switch", 501, True, snaps))
        self.assertTrue(w("pre-delete", 450, False, snaps))        # off: compared with the exact ones only

    def test_retention(self):
        b = self.b
        raw = [snap(b, NOW - h * HOUR) for h in range(0, 72, 6)]                 # every 6 h for 3 days
        raw += [snap(b, NOW - d * DAY - 1800) for d in range(4, 30)]             # one a day, older
        raw += [snap(b, NOW - w * 7 * DAY - 7200) for w in range(5, 20)]         # weekly, much older
        snaps = self.clean(*raw)
        kept, gone = set(s["name"] for s in snaps), []
        for _ in range(20):
            names = b.prune([s for s in snaps if s["name"] in kept], NOW, 48, 14, 8)
            if not names:
                break
            self.assertLessEqual(len(names), b.MAX_PRUNE)
            gone += names
            kept -= set(names)
        left = [s for s in snaps if s["name"] in kept]
        for s in snaps:
            if NOW - s["at"] < 48 * HOUR:
                self.assertIn(s["name"], kept)                                   # everything for 48 h
        self.assertTrue(all(NOW - s["at"] < 8 * 7 * DAY for s in left))          # nothing past 8 weeks
        days = {datetime.fromtimestamp(s["at"], timezone.utc).date() for s in snaps if NOW - s["at"] < 14 * DAY}
        self.assertEqual(days, {datetime.fromtimestamp(s["at"], timezone.utc).date() for s in left
                                if NOW - s["at"] < 14 * DAY})                    # a daily one for 14 days
        older = [s for s in left if NOW - s["at"] >= 14 * DAY]
        weeks = [tuple(datetime.fromtimestamp(s["at"], timezone.utc).isocalendar()[:2]) for s in older]
        self.assertEqual(len(weeks), len(set(weeks)))                            # then one per week
        self.assertTrue(older)

    def test_retention_never_empties_or_touches_a_restore(self):
        b = self.b
        ancient = self.clean(*[snap(b, NOW - 400 * DAY - i * DAY) for i in range(5)])
        self.assertEqual(len(b.prune(ancient, NOW, 48, 14, 8)), 3)               # the 2 newest always stay
        at = NOW - 300 * DAY
        busy = self.clean(snap(b, NOW - 390 * DAY, restore="pending", restore_at=at), snap(b, at, "pre-restore"),
                          snap(b, NOW - 5 * HOUR - 60 * DAY, ready=False), *[snap(b, NOW - i * HOUR) for i in range(3)])
        stuck = busy[2]["name"]
        self.assertEqual(b.prune(busy, NOW, 48, 14, 8), [stuck])                 # never finished, a day old: goes
        self.assertEqual(b.prune(busy, NOW - 60 * DAY, 48, 14, 8)[:1], [])       # still being made: left alone

    def test_an_unfinished_backup_never_takes_a_slot(self):
        b = self.b
        day = NOW - 5 * DAY
        good, failed = snap(b, day, "shutdown"), dict(snap(b, day + 600, "hourly"), status="FAILED")
        newer = [snap(b, NOW - i * HOUR) for i in range(3)]
        snaps = self.clean(good, failed, *newer)
        self.assertEqual(b.prune(snaps, NOW, 48, 14, 8), [failed["name"]])       # the good one keeps that day
        only_failed = self.clean(dict(snap(b, NOW - 60, chg=NOW), status="FAILED"))
        marker = {"at": NOW, "chg": NOW - 30, "req": 0}
        self.assertEqual(b.due(NOW, True, marker, 0, only_failed, HOUR, 600), "hourly")   # it backed nothing up
        self.assertTrue(b.worth_taking("pre-delete", 0, True, only_failed))
        self.assertEqual(len(b.prune(self.clean(*newer[:2], failed), NOW, 48, 14, 8)), 1)  # nor one of "the 2 newest"

    def test_chat_backups_cannot_crowd_out_the_rest(self):
        b = self.b
        chats = [snap(b, NOW - i * 600 - 1, "chat") for i in range(288)]         # one per 10 min for 48 h
        snaps = self.clean(*chats, snap(b, NOW - 30 * 60, "hourly"))
        left = {s["name"] for s in snaps}
        for _ in range(40):
            names = b.prune([s for s in snaps if s["name"] in left], NOW, 48, 14, 8)
            if not names:
                break
            left -= set(names)
        kept_chats = [n for n in left if n.endswith("-chat")]
        self.assertLessEqual(len(kept_chats), b.MAX_CHAT_KEPT + 3)               # + a daily/weekly pick or two
        self.assertGreaterEqual(len(kept_chats), b.MAX_CHAT_KEPT)
        self.assertIn(b.snap_name("hourly", NOW - 30 * 60), left)

    def test_signed_url(self):
        b, seen = self.b, []

        def sign(payload):
            seen.append(payload.decode())
            return b"\x01\x02"
        obj = b.export_object("my-world", "0123456789abcdef", NOW)
        self.assertTrue(b.OBJECT_RE.fullmatch(obj))
        url = b.signed_url(sign, "page@p.iam.gserviceaccount.com", "bkt", obj, "PUT", 3600, NOW,
                           headers={"x-goog-content-length-range": "0,5"})
        self.assertTrue(url.startswith(f"https://storage.googleapis.com/bkt/{obj}?X-Goog-Algorithm=GOOG4-RSA-SHA256&"))
        self.assertIn("X-Goog-SignedHeaders=host%3Bx-goog-content-length-range", url)
        self.assertIn("X-Goog-Expires=3600", url)
        self.assertTrue(url.endswith("&X-Goog-Signature=0102"))
        self.assertEqual(seen[0].split("\n")[0], "GOOG4-RSA-SHA256")
        for bad in ("exports/../x.zip", "other/world-20270115-080000-0123456789abcdef.zip", obj + "\n"):
            with self.assertRaises(AssertionError):
                b.signed_url(sign, "a@b", "bkt", bad, "GET", 60, NOW)
        with self.assertRaises(AssertionError):
            b.signed_url(sign, "a@b", "bkt", obj, "DELETE", 60, NOW)


# --------------------------------------------------------------------------- the page

class PageBase(unittest.TestCase):
    env = {"BACKUP_URL": "https://backup.example", "EXPORT_BUCKET": "bkt", "PAGE_SA": "page@p.iam.gserviceaccount.com"}

    def setUp(self):
        self.main = load_main(**self.env)
        self.main.ping_cached = lambda host, port: None
        self.api = FakeCompute(self.main)
        self.main._api = self.api
        self.asked, self.answers = [], {}

        def call_backup(action, timeout=30, **args):
            self.asked.append((action, args))
            ans = self.answers.get(action, {"ok": True})
            if isinstance(ans, Exception):
                raise ans
            return ans
        self.main.call_backup = call_backup


class PageBackups(PageBase):
    def test_a_key_alone_gets_nothing(self):
        for method, path in (("GET", "/api/backups"), ("POST", "/api/backups/now"), ("POST", "/api/backups/restore"),
                             ("POST", "/api/backups/export"), ("POST", "/api/backups/download")):
            for key in (FRIEND, OWNER):   # without the Google sign-in, the owner is a friend too
                code, body = call(self.main, method, path, key, {} if method == "POST" else None, signed_in=False)
                self.assertEqual(code, 403, path)
                self.assertRegex(body["error"], r"^Only the owner( or a moderator)? can ")
            self.assertEqual(call(self.main, method, path, "wrong", {})[0], 404, path)
        self.assertEqual((self.asked, self.api.calls), ([], []))

    def test_every_backup_action_goes_through_the_permission_table(self):
        # Who may do what is main.PERMS (role x action for every route: tests/test_roles.py).
        # Take a permission away from everyone and its routes close, the owner's included.
        routes = {"backup.list": [("GET", "/api/backups")], "backup.now": [("POST", "/api/backups/now")],
                  "backup.restore": [("POST", "/api/backups/restore")],
                  "backup.export": [("POST", "/api/backups/export"), ("POST", "/api/backups/download")]}
        for perm, paths in routes.items():
            saved = self.main.PERMS[perm]
            self.main.PERMS[perm] = ()
            try:
                for method, path in paths:
                    self.assertEqual(call(self.main, method, path, OWNER, {} if method == "POST" else None)[0], 403, path)
            finally:
                self.main.PERMS[perm] = saved
        self.assertEqual(self.asked, [])
        self.assertFalse(hasattr(self.main, "owner_only") or hasattr(self.main, "is_owner"))

    def test_list_is_revalidated(self):
        b = self.main.backups
        good = {"name": b.snap_name("chat", NOW), "at": NOW, "reason": "chat", "world": "world", "mb": 12,
                "live": True, "ready": True, "labels": {"x": "y"}, "url": "https://evil.example"}
        self.answers["list"] = {"ok": True, "restore": {"state": "pending", "from": good["name"], "at": NOW},
                                "backups": [good, dict(good, name="<script>"), dict(good, reason="nope"), "junk",
                                            dict(good, name=b.snap_name("manual", NOW - 5), reason="manual", at=NOW - 5,
                                                 world="<b>", mb="big")]}
        code, out = call(self.main, "GET", "/api/backups", OWNER)
        self.assertEqual(code, 200)
        self.assertEqual([x["reason"] for x in out["backups"]], ["chat", "manual"])
        self.assertEqual(set(out["backups"][0]), {"name", "at", "reason", "world", "mb", "live", "ready"})
        self.assertEqual((out["backups"][1]["world"], out["backups"][1]["mb"]), (None, None))
        self.assertEqual(out["restore"], {"state": "pending", "from": good["name"], "at": NOW})
        call(self.main, "GET", "/api/backups", OWNER)
        self.assertEqual(len(self.asked), 1)   # cached for a few seconds

    def test_back_up_now_and_fixed_errors(self):
        self.answers["snapshot"] = {"ok": True, "name": self.main.backups.snap_name("manual", NOW)}
        code, out = call(self.main, "POST", "/api/backups/now", OWNER, {})
        self.assertEqual(code, 200)
        self.assertIn("mc-world-", out["message"])
        self.assertEqual(self.asked, [("snapshot", {"reason": "manual"})])
        self.answers["snapshot"] = self.main.BackupError("x", "too_soon")
        self.assertEqual(call(self.main, "POST", "/api/backups/now", OWNER, {}),
                         (409, {"error": self.main.BACKUP_ERRORS["too_soon"]}))
        self.answers["snapshot"] = self.main.BackupError("<script>alert(1)</script>", "<script>")
        code, out = call(self.main, "POST", "/api/backups/now", OWNER, {})
        self.assertEqual((code, out["error"]), (502, self.main.BACKUP_ERRORS["failed"] + " Check the mc-backup function's logs."))

    def test_backup_before_a_switch_never_blocks_it(self):
        self.api.inst["status"] = "RUNNING"
        cfg = {"v": 1, "rev": 1, "world": "world", "players": [], "delete": [],
               "worlds": {n: {"seed": "", "mode": "survival", "difficulty": "normal", "level_type": "normal",
                              "hardcore": False, "created": 0} for n in ("world", "two")}}
        self.api.inst["metadata"]["items"].append({"key": "mc-config", "value": json.dumps(cfg)})
        code, out = call(self.main, "POST", "/api/world/switch", OWNER, {"name": "two"})
        self.assertEqual(code, 200)
        self.assertIn("A backup was taken first.", out["message"])
        self.assertEqual(self.asked, [("snapshot", {"reason": "pre-switch"})])
        self.assertEqual(self.api.config()["world"], "two")
        self.answers["snapshot"] = self.main.BackupError("down")
        code, out = call(self.main, "POST", "/api/world/switch", OWNER, {"name": "world"})
        self.assertEqual(code, 200)
        self.assertIn("backup before it failed", out["message"])
        self.answers["snapshot"] = {"ok": True, "skipped": True}
        code, out = call(self.main, "POST", "/api/world/switch", OWNER, {"name": "two"})
        self.assertNotIn("backup", out["message"].lower())

    def test_no_delete_without_a_backup(self):
        cfg = {"v": 1, "rev": 1, "world": "world", "players": [], "delete": [],
               "worlds": {n: {"seed": "", "mode": "survival", "difficulty": "normal", "level_type": "normal",
                              "hardcore": False, "created": 0} for n in ("world", "old")}}
        self.api.inst["metadata"]["items"].append({"key": "mc-config", "value": json.dumps(cfg)})
        self.answers["snapshot"] = self.main.BackupError("down")
        code, out = call(self.main, "POST", "/api/world/delete", OWNER, {"name": "old", "confirm": "old"})
        self.assertEqual(code, 502)
        self.assertIn("nothing was deleted", out["error"])
        self.assertEqual(self.api.config()["delete"], [])
        self.assertFalse(any(c[1] == "/setMetadata" for c in self.api.calls))
        self.answers["snapshot"] = {"ok": True, "name": "x"}
        code, out = call(self.main, "POST", "/api/world/delete", OWNER, {"name": "old", "confirm": "old"})
        self.assertEqual((code, self.api.config()["delete"]), (200, ["old"]))
        self.assertEqual(self.asked[-1], ("snapshot", {"reason": "pre-delete"}))

    def test_restore_needs_the_world_name_and_clears_pending_deletes(self):
        name = self.main.backups.snap_name("shutdown", NOW)
        for body in ({"name": name}, {"name": name, "confirm": "wrong"}, {"name": name, "confirm": "world\n"},
                     {"name": "../x", "confirm": "world"}, {"name": name + "\n", "confirm": "world"}):
            self.assertEqual(call(self.main, "POST", "/api/backups/restore", OWNER, body)[0], 400, body)
        self.assertEqual(self.asked, [])
        cfg = {"v": 1, "rev": 4, "world": "world", "players": [], "delete": ["gone"],
               "worlds": {"world": {"seed": "", "mode": "survival", "difficulty": "normal", "level_type": "normal",
                                    "hardcore": False, "created": 0}}}
        self.api.inst["metadata"]["items"].append({"key": "mc-config", "value": json.dumps(cfg)})
        code, out = call(self.main, "POST", "/api/backups/restore", OWNER, {"name": name, "confirm": "world"})
        self.assertEqual(code, 200)
        self.assertEqual(self.asked, [("restore", {"name": name}), ("tick", {})])
        self.assertEqual(self.api.config()["delete"], [])   # or the restored world would be deleted again
        order = [c[1] for c in self.api.calls if c[1] in ("/setLabels", "/setMetadata")]
        self.assertEqual(order[-1], "/setLabels")            # the VM is marked before the restore is asked for
        self.assertIn("mc-restore", self.api.inst["labels"])
        self.answers["restore"] = self.main.BackupError("x", "restore_running")
        self.assertEqual(call(self.main, "POST", "/api/backups/restore", OWNER, {"name": name, "confirm": "world"})[0], 409)

    def test_nobody_can_start_the_server_while_a_restore_runs(self):
        """From the request on: while the VM is stopping and the current disk is being
        snapshotted, the disk is still attached, and a start would end in a hot detach."""
        name = self.main.backups.snap_name("shutdown", NOW)
        cfg = {"v": 1, "rev": 1, "world": "world", "players": [], "delete": [],
               "worlds": {n: {"seed": "", "mode": "survival", "difficulty": "normal", "level_type": "normal",
                              "hardcore": False, "created": 0} for n in ("world", "two")}}
        self.api.inst["metadata"]["items"].append({"key": "mc-config", "value": json.dumps(cfg)})
        self.assertEqual(call(self.main, "POST", "/api/backups/restore", OWNER, {"name": name, "confirm": "world"})[0], 200)
        self.answers["list"] = {"ok": True, "backups": [], "restore": {"state": "pending", "from": name, "at": NOW}}
        tries = ((FRIEND, "/api/start", None), (OWNER, "/api/start", None),
                 (OWNER, "/api/world/switch", {"name": "two"}), (OWNER, "/api/world/switch", {"name": "world"}),
                 (OWNER, "/api/world/create", {"name": "three", "mode": "survival", "difficulty": "normal",
                                               "level_type": "normal"}))
        for key, path, body in tries:
            code, out = call(self.main, "POST", path, key, body)
            self.assertEqual(code, 409, path)
            self.assertIn("being restored", out["error"])
        self.answers["list"] = self.main.BackupError("unreachable")       # can't tell: stays blocked
        self.assertEqual(call(self.main, "POST", "/api/start", FRIEND)[0], 409)
        self.assertFalse(any(c[1] == "/start" for c in self.api.calls))
        self.assertEqual(self.api.config()["world"], "world")             # no switch was saved either
        self.answers["list"] = {"ok": True, "backups": [], "restore": {"state": "done", "from": name, "at": NOW}}
        self.assertEqual(call(self.main, "POST", "/api/start", FRIEND)[0], 200)   # over: unblocked by itself
        self.assertNotIn("mc-restore", self.api.inst["labels"])
        self.assertTrue(any(c[1] == "/start" for c in self.api.calls))

    def test_a_restore_that_was_refused_does_not_block_starts_for_long(self):
        name = self.main.backups.snap_name("shutdown", NOW)
        self.answers["restore"] = self.main.BackupError("x", "no_such_backup")
        self.assertEqual(call(self.main, "POST", "/api/backups/restore", OWNER, {"name": name, "confirm": "world"})[0], 409)
        self.answers["list"] = {"ok": True, "backups": [], "restore": None}
        self.assertEqual(call(self.main, "POST", "/api/start", FRIEND)[0], 200)
        self.assertNotIn("mc-restore", self.api.inst["labels"])

    def test_starts_ask_the_backup_function_only_during_a_restore(self):
        self.assertEqual(call(self.main, "POST", "/api/start", FRIEND)[0], 200)
        self.assertEqual(self.asked, [])

    def test_no_start_while_the_world_disk_is_detached(self):
        self.api.inst["disks"] = [{"deviceName": "persistent-disk-0", "boot": True}]
        for key in (OWNER, FRIEND):
            code, out = call(self.main, "POST", "/api/start", key)
            self.assertEqual(code, 409)
            self.assertIn("restored", out["error"])
        self.assertFalse(any(c[1] == "/start" for c in self.api.calls))

    def test_stop_lets_the_backup_function_look_first(self):
        self.api.inst["status"] = "RUNNING"
        self.assertEqual(call(self.main, "POST", "/api/stop", OWNER)[0], 200)
        self.assertEqual(self.asked, [("savelogs", {}), ("tick", {})])   # the log tail is saved first


class StartFlow(PageBase):
    """What a refused start says, how cloud errors read by role, and RESTORING in the status."""

    def test_cooldown_in_minutes_with_a_time(self):
        now = time.time()
        self.api.inst["lastStartTimestamp"] = iso(now - 60)
        code, out = call(self.main, "POST", "/api/start", FRIEND)
        self.assertEqual(code, 429)
        self.assertEqual(out["error"], "The server was switched on a few minutes ago and has stopped again. "
                                       "You can start it again in about 4 minutes.")
        self.assertAlmostEqual(out["retry_at"], now + 240, delta=3)
        self.api.inst["lastStartTimestamp"] = iso(now - 250)
        self.assertIn("in about 1 minute.", call(self.main, "POST", "/api/start", FRIEND)[1]["error"])

    def test_hourly_cap_says_how_many_and_until_when(self):
        now = time.time()
        self.main._starts[:] = [now - 3000, now - 2000, now - 1000, now - 500]
        code, out = call(self.main, "POST", "/api/start", FRIEND)
        self.assertEqual(code, 429)
        at = int(now - 3000 + 3600) + 1
        self.assertEqual(out["retry_at"], at)
        self.assertEqual(out["error"], "The server has been started 4 times in the last hour. Try again after "
                                       + time.strftime("%H:%M", time.gmtime(at)) + " UTC.")
        self.assertFalse(any(c[1] == "/start" for c in self.api.calls))

    def test_cloud_errors_are_technical_for_the_owner_only(self):
        def broken(*a, **k):
            raise self.main.ComputeError("boom")
        self.main.do_start = broken
        self.main._starts[:] = []
        friend = call(self.main, "POST", "/api/start", FRIEND)
        self.assertEqual(friend, (502, {"error": "Something went wrong on our side. Try again in a minute. "
                                                 "If it keeps happening, tell the owner."}))
        self.assertIn("function logs", call(self.main, "POST", "/api/start", OWNER)[1]["error"])

    def test_status_says_restoring_until_the_restore_is_over(self):
        status = lambda: call(self.main, "GET", "/api/status", FRIEND)[1]
        self.assertFalse(status()["restoring"])
        self.assertEqual(self.asked, [])   # no label, no question to the backup function
        name = self.main.backups.snap_name("shutdown", NOW)
        self.assertEqual(call(self.main, "POST", "/api/backups/restore", OWNER, {"name": name, "confirm": "world"})[0], 200)
        self.answers["list"] = {"ok": True, "backups": [], "restore": {"state": "pending", "from": name, "at": NOW}}
        self.assertTrue(status()["restoring"])
        asked = len(self.asked)
        self.assertTrue(status()["restoring"])
        self.assertEqual(len(self.asked), asked)   # asked at most every RESTORE_RECHECK seconds
        self.answers["list"] = {"ok": True, "backups": [], "restore": {"state": "done", "from": name, "at": NOW}}
        self.main._restore_seen["at"] = 0
        self.assertFalse(status()["restoring"])
        self.assertNotIn("mc-restore", self.api.inst["labels"])
        self.api.inst["disks"] = [{"deviceName": "persistent-disk-0", "boot": True}]   # world disk off: a restore
        self.assertTrue(status()["restoring"])

    def test_a_failed_label_clean_up_never_fails_the_status(self):
        name = self.main.backups.snap_name("shutdown", NOW)
        self.assertEqual(call(self.main, "POST", "/api/backups/restore", OWNER, {"name": name, "confirm": "world"})[0], 200)
        self.answers["list"] = {"ok": True, "backups": [], "restore": {"state": "done", "from": name, "at": NOW}}

        def broken(inst, labels):
            raise self.main.ComputeError("labels refused")
        self.main.set_labels = broken
        code, out = call(self.main, "GET", "/api/status", FRIEND)
        self.assertEqual((code, out["restoring"]), (200, False))   # over, even though the label stays for now
        self.assertIn("mc-restore", self.api.inst["labels"])
        self.main._restore_seen["at"] = 0
        self.answers["list"] = self.main.BackupError("down")       # can't tell: still a normal answer
        self.assertEqual(call(self.main, "GET", "/api/status", FRIEND)[0], 200)

    def test_one_restore_check_at_a_time(self):
        name = self.main.backups.snap_name("shutdown", NOW)
        self.assertEqual(call(self.main, "POST", "/api/backups/restore", OWNER, {"name": name, "confirm": "world"})[0], 200)
        self.answers["list"] = {"ok": True, "backups": [], "restore": {"state": "pending", "from": name, "at": NOW}}
        asked = len(self.asked)
        self.assertTrue(self.main._restore_check_lock.acquire(blocking=False))   # another request is checking
        try:
            self.assertTrue(call(self.main, "GET", "/api/status", FRIEND)[1]["restoring"])   # the last answer
            self.assertEqual(len(self.asked), asked)                                         # and no second check
        finally:
            self.main._restore_check_lock.release()
        call(self.main, "GET", "/api/status", FRIEND)
        self.assertEqual(self.asked[asked][0], "list")


class PageExport(PageBase):
    def setUp(self):
        super().setUp()
        self.signed = []
        self.main.sign_blob = lambda payload: self.signed.append(payload) or b"\xab\xcd"
        self.api.inst.update(status="RUNNING", lastStartTimestamp=iso(time.time() - 600))
        self.api.guest = {"v": 1, "at": int(time.time()), "rev": 0, "world": "world", "phase": "idle"}

    def test_server_off_starts_it_and_queues_the_request(self):
        # see tests/test_queue.py for the rest (cancel, the budget stop, a restore, not twice)
        self.api.inst["status"] = "TERMINATED"
        code, out = call(self.main, "POST", "/api/backups/export", OWNER, {})
        self.assertEqual((code, out["queued"], out["export"]["state"]), (200, True, "queued"))
        self.assertIn("starts when the server is up", out["message"])

    def test_request_goes_to_the_agent_with_a_signed_upload_url(self):
        code, out = call(self.main, "POST", "/api/backups/export", OWNER, {})
        self.assertEqual(code, 200)
        items = {i["key"]: i["value"] for i in self.api.inst["metadata"]["items"]}
        req = json.loads(items["mc-export"])
        self.assertEqual((req["id"], req["world"]), (out["export"]["id"], "world"))
        self.assertIn("startup-script", items)                      # nothing else was touched
        agent = load_agent()
        parsed = agent.parse_export(items["mc-export"])             # the agent accepts exactly this
        self.assertEqual((parsed["id"], parsed["world"], parsed["max_bytes"]), (req["id"], "world", 20_000_000_000))
        self.assertIn("X-Goog-SignedHeaders=host%3Bx-goog-content-length-range", req["url"])
        self.assertIn("X-Goog-Expires=1800", req["url"])
        self.assertEqual(len(self.signed), 1)
        self.assertNotIn("url", out.get("export", {}))              # the upload link never reaches a browser
        self.assertNotIn(req["url"], json.dumps(out))

        # Second request while the agent is still at it: refused.
        self.main._guest_cache[0] = 0
        self.api.guest["export"] = {"id": req["id"], "state": "zipping"}
        self.assertEqual(call(self.main, "POST", "/api/backups/export", OWNER, {})[0], 409)
        self.main._guest_cache[0] = 0
        st = call(self.main, "GET", "/api/status", OWNER)[1]
        self.assertEqual(st["export"], {"id": req["id"], "state": "zipping"})
        self.assertNotIn("export", call(self.main, "GET", "/api/status", FRIEND)[1])

    def test_download_link_only_for_the_current_export_that_exists(self):
        export_id = call(self.main, "POST", "/api/backups/export", OWNER, {})[1]["export"]["id"]
        real, gets = self.api, []

        def api(method, url, timeout=15, **kw):
            if url.startswith("https://storage.googleapis.com/storage/v1/b/bkt/o/"):
                gets.append(url)
                if self.missing:
                    raise self.main.NotFound("no object")
                return {}
            return real(method, url, timeout=timeout, **kw)
        self.main._api = api
        self.missing = True
        self.assertEqual(call(self.main, "POST", "/api/backups/download", OWNER, {"id": export_id})[0], 404)
        self.missing = False
        self.assertEqual(call(self.main, "POST", "/api/backups/download", OWNER, {"id": "0" * 16})[0], 404)
        self.assertEqual(call(self.main, "POST", "/api/backups/download", OWNER, {"id": ["x"]})[0], 404)
        code, out = call(self.main, "POST", "/api/backups/download", OWNER, {"id": export_id})
        self.assertEqual(code, 200)
        self.assertTrue(out["url"].startswith("https://storage.googleapis.com/bkt/exports/world-"))
        self.assertIn("X-Goog-Expires=600", out["url"])
        items = {i["key"]: i["value"] for i in self.api.inst["metadata"]["items"]}
        self.assertNotIn("url", json.loads(items["mc-export"]))          # the upload link is gone from the VM
        self.assertNotIn("X-Goog-Signature", items["mc-export"])
        self.assertIsNone(load_agent().parse_export(items["mc-export"]))
        self.assertEqual(call(self.main, "POST", "/api/backups/download", OWNER, {"id": export_id})[0], 200)
        old = json.loads(items["mc-export"])
        old["at"] -= 86400 + 60                                           # a day old: no more links
        self.api.inst["metadata"]["items"] = [i for i in self.api.inst["metadata"]["items"] if i["key"] != "mc-export"]
        self.api.inst["metadata"]["items"].append({"key": "mc-export", "value": json.dumps(old)})
        self.assertEqual(call(self.main, "POST", "/api/backups/download", OWNER, {"id": export_id})[0], 404)
        self.assertIn("response-content-disposition=attachment", out["url"])
        self.assertIn("exports%2Fworld-", gets[-1])

    def test_agent_report_is_cleaned(self):
        c = self.main.clean_state
        self.assertEqual(c({"export": {"id": "a" * 16, "state": "done", "x": 1}})["export"], {"id": "a" * 16, "state": "done"})
        for bad in ({"id": "a" * 16, "state": "<script>"}, {"id": "../etc", "state": "done"}, "done", None):
            self.assertIsNone(c({"export": bad})["export"])


# --------------------------------------------------------------------------- the backup function

class FakeCloud:
    """The slice of Compute Engine the backup function uses: one VM, one disk, snapshots."""

    def __init__(self, main, status="RUNNING"):
        self.main, self.calls, self.marker = main, [], None
        self.inst = {"status": status, "lastStartTimestamp": iso(time.time() - 3600), "metadata": {"items": []},
                     "disks": [{"deviceName": "boot"}, {"deviceName": "world"}]}
        self.disk = {"name": "minecraft-world", "labels": {}, "labelFingerprint": "df",
                     "creationTimestamp": iso(time.time() - 90 * DAY)}
        self.snaps = {}
        self.snapshot_ready = True

    def add(self, raw):
        self.snaps[raw["name"]] = raw

    def __call__(self, method, url, timeout=15, **kw):
        body = kw.get("json")
        self.calls.append((method, url.split("/compute/v1/projects/test-project", 1)[-1], body))
        done = {"status": "DONE", "name": "op"}
        tail = url.split("/instances/mc", 1)[-1] if "/instances/mc" in url else None
        if tail == "" and method == "GET":
            return copy.deepcopy(self.inst)
        if tail is not None and tail.startswith("/getGuestAttributes"):
            assert "mc%2Fbackup" in tail
            if self.marker is None:
                raise self.main.NotFound("none")
            return {"variableValue": json.dumps(self.marker)}
        if tail == "/stop":
            self.inst["status"] = "STOPPING"
            return done
        if tail == "/detachDisk":
            assert kw["params"] == {"deviceName": "world"} and self.inst["status"] == "TERMINATED"
            self.inst["disks"] = [d for d in self.inst["disks"] if d["deviceName"] != "world"]
            return done
        if tail == "/attachDisk":
            assert body["deviceName"] == "world" and body["source"] == DISK and self.disk
            self.inst["disks"].append({"deviceName": "world"})
            return done
        if url == DISK:
            if self.disk is None:
                raise self.main.NotFound("no disk")
            if method == "GET":
                return copy.deepcopy(self.disk)
            if method == "DELETE":
                assert not any(d["deviceName"] == "world" for d in self.inst["disks"]), "deleted while attached"
                self.disk = None
                return done
        if url == DISK + "/setLabels":
            assert body["labelFingerprint"] == self.disk["labelFingerprint"]
            self.disk["labels"] = body["labels"]
            return done
        if url == DISK + "/createSnapshot":
            assert self.main.backups.SNAP_RE.fullmatch(body["name"]) and body["name"] not in self.snaps
            self.snaps[body["name"]] = {
                "name": body["name"], "labels": body["labels"], "labelFingerprint": "sf", "sourceDisk": DISK,
                "creationTimestamp": iso(time.time()), "status": "READY" if self.snapshot_ready else "CREATING",
                "storageBytes": "1000000", "diskSizeGb": "20", "selfLink": f"{SNAPS}/{body['name']}"}
            return done
        if url == DISK.rsplit("/", 1)[0] and method == "POST":
            assert self.disk is None and body["name"] == "minecraft-world"
            self.disk = {"name": body["name"], "labels": {}, "labelFingerprint": "new",
                         "sourceSnapshot": body["sourceSnapshot"], "sizeGb": body["sizeGb"],
                         "creationTimestamp": iso(time.time())}
            return done
        if url == SNAPS and method == "GET":
            return {"items": [copy.deepcopy(s) for s in self.snaps.values()]
                    + [{"name": "unrelated", "labels": {}, "sourceDisk": DISK, "status": "READY"}]}
        if url.startswith(SNAPS + "/"):
            name, _, verb = url[len(SNAPS) + 1:].partition("/")
            if name not in self.snaps:
                raise self.main.NotFound("no snapshot")
            if method == "GET":
                return copy.deepcopy(self.snaps[name])
            if method == "DELETE":
                del self.snaps[name]
                return done
            if verb == "setLabels":
                self.snaps[name]["labels"] = body["labels"]
                return done
        if "/operations/" in url:
            return done
        raise AssertionError(f"unexpected API call {method} {url}")

    def did(self, suffix):
        return [c for c in self.calls if c[1].endswith(suffix)]


class Function(unittest.TestCase):
    def setUp(self):
        self.main = load_main(DISK="minecraft-world")
        self.b = self.main.backups
        self.cloud = FakeCloud(self.main)
        self.main._api = self.cloud
        self.now = int(time.time())

    def post(self, body, method="POST"):
        out, code, _ = self.main.backup(FakeRequest(method, "/", body=body))
        return code, json.loads(out)

    def reasons(self):
        return sorted(s["labels"]["mc-reason"] for s in self.cloud.snaps.values())

    def test_rejects_anything_unexpected(self):
        for body in ({}, {"action": "delete"}, {"action": "snapshot", "reason": "hourly"},
                     {"action": "snapshot", "reason": "pre-restore"}, {"action": "restore", "name": "unrelated"},
                     {"action": "restore", "name": ["x"]}, {"action": ["tick"]}):
            self.assertEqual(self.post(body)[0], 400, body)
        self.assertEqual(self.post({"action": "tick"}, method="GET")[0], 400)
        self.assertEqual(self.cloud.calls, [])

    def test_tick_backs_up_only_when_the_world_changed(self):
        self.assertEqual(self.post({"action": "tick"})[1]["took"], None)           # no agent report yet
        self.cloud.marker = {"v": 1, "at": self.now, "chg": 0, "req": 0}
        self.assertEqual(self.post({"action": "tick"})[1]["took"], None)           # running, nothing changed
        self.cloud.marker["chg"] = self.now - 30
        took = self.post({"action": "tick"})[1]["took"]
        self.assertTrue(took.endswith("-hourly"))
        labels = self.cloud.snaps[took]["labels"]
        self.assertEqual((labels["mc-backup"], labels["mc-chg"], labels["mc-live"], labels["mc-world"]),
                         ("world", str(self.now - 30), "1", "world"))
        self.assertEqual(self.cloud.disk["labels"]["mc-seen-chg"], str(self.now - 30))
        self.cloud.marker["chg"] = self.now - 5                                    # more play, same hour
        self.assertEqual(self.post({"action": "tick"})[1]["took"], None)
        self.assertEqual(self.cloud.disk["labels"]["mc-seen-chg"], str(self.now - 5))
        self.assertEqual(self.reasons(), ["hourly"])

    def test_stale_or_old_boot_marker_is_ignored(self):
        self.cloud.marker = {"v": 1, "at": self.now - 7200, "chg": self.now - 7300, "req": 0}   # before this boot
        self.assertEqual(self.post({"action": "tick"})[1]["took"], None)
        self.assertNotIn("mc-seen-chg", self.cloud.disk["labels"])

    def test_one_exact_backup_after_shutdown(self):
        self.cloud.marker = {"v": 1, "at": self.now, "chg": self.now - 30, "req": 0}
        self.post({"action": "tick"})                                              # hourly, live
        self.cloud.inst["status"], self.cloud.marker = "STOPPING", None
        self.assertEqual(self.post({"action": "tick"})[1]["took"], None)           # not while it's still saving
        self.cloud.inst["status"] = "TERMINATED"
        took = self.post({"action": "tick"})[1]["took"]
        self.assertTrue(took.endswith("-shutdown"))
        self.assertEqual(self.cloud.snaps[took]["labels"]["mc-live"], "0")
        self.assertEqual(self.post({"action": "tick"})[1]["took"], None)           # only once
        self.assertEqual(self.reasons(), ["hourly", "shutdown"])

    def test_nothing_changed_nothing_taken_while_off(self):
        self.cloud.inst["status"] = "TERMINATED"
        self.assertEqual(self.post({"action": "tick"})[1], {"ok": True, "took": None, "deleted": []})
        self.assertFalse(self.cloud.did("/createSnapshot"))

    def test_chat_backup(self):
        self.cloud.add(snap(self.b, self.now - 600, chg=self.now - 700))
        self.cloud.marker = {"v": 1, "at": self.now, "chg": self.now - 20, "req": self.now - 20}
        self.assertTrue(self.post({"action": "tick"})[1]["took"].endswith("-chat"))
        self.assertEqual(self.post({"action": "tick"})[1]["took"], None)

    def test_tick_prunes_only_our_old_snapshots(self):
        for d in (100, 101, 102, 103):
            self.cloud.add(snap(self.b, self.now - d * DAY))
        self.cloud.inst["status"] = "TERMINATED"
        deleted = self.post({"action": "tick"})[1]["deleted"]
        self.assertEqual(len(deleted), 2)
        self.assertEqual(len(self.cloud.snaps), 2)
        self.assertFalse(any("unrelated" in c[1] for c in self.cloud.calls))

    def test_page_snapshot_requests(self):
        code, out = self.post({"action": "snapshot", "reason": "manual"})
        self.assertTrue(out["ok"] and out["name"].endswith("-manual"))
        self.assertEqual(self.post({"action": "snapshot", "reason": "manual"})[1], {"ok": False, "error": "too_soon"})
        self.assertEqual(self.post({"action": "snapshot", "reason": "pre-switch"})[1], {"ok": True, "skipped": True})
        self.cloud.marker = {"v": 1, "at": self.now, "chg": self.now, "req": 0}
        out = self.post({"action": "snapshot", "reason": "pre-delete"})[1]
        self.assertTrue(out["name"].endswith("-pre-delete"))

    def test_list_shows_no_internals(self):
        self.cloud.add(snap(self.b, self.now - 600, restore="done", restore_at=self.now - 500))
        out = self.post({"action": "list"})[1]
        self.assertEqual(len(out["backups"]), 1)
        self.assertEqual(set(out["backups"][0]), {"name", "at", "reason", "world", "mb", "live", "ready"})
        self.assertEqual(out["restore"]["state"], "done")

    def test_api_failure_is_a_fixed_error(self):
        def boom(*a, **k):
            raise self.main.ComputeError("secret details")
        self.main._api = boom
        self.assertEqual(self.post({"action": "tick"}), (500, {"ok": False, "error": "failed"}))
        self.assertEqual(self.post({"action": "snapshot", "reason": "manual"}), (200, {"ok": False, "error": "failed"}))

    # ---- restore

    def request_restore(self):
        target = snap(self.b, self.now - DAY, "shutdown", chg=5, live=False)
        self.cloud.add(target)
        self.assertEqual(self.post({"action": "restore", "name": target["name"]})[1], {"ok": True})
        return target["name"]

    def test_restore_request_is_checked(self):
        name = self.b.snap_name("manual", self.now - 50)
        self.assertEqual(self.post({"action": "restore", "name": name})[1]["error"], "no_such_backup")
        self.cloud.add(snap(self.b, self.now - 50, "manual", ready=False))
        self.assertEqual(self.post({"action": "restore", "name": name})[1]["error"], "not_ready")
        target = self.request_restore()
        self.assertEqual(self.cloud.inst["status"], "STOPPING")
        self.assertEqual(self.post({"action": "restore", "name": target})[1]["error"], "restore_running")
        self.assertEqual(self.post({"action": "snapshot", "reason": "manual"})[1]["error"], "restore_running")

    def test_restore_runs_in_safe_order_and_resumes(self):
        target = self.request_restore()
        at = int(self.cloud.snaps[target]["labels"]["mc-restore-at"])
        pre = self.b.pre_restore_name(at)
        t = self.main.backup_tick

        def step():
            return self.main.restore_step(self.main.pending_restore(self.main.list_backups()), [])
        self.assertEqual(step(), "wait")                       # still stopping: nothing touched
        self.assertFalse(self.cloud.did("/createSnapshot"))
        self.cloud.inst["status"] = "TERMINATED"
        self.cloud.snapshot_ready = False
        self.assertEqual(step(), "wait")                       # the current disk is backed up first...
        self.assertEqual(self.cloud.snaps[pre]["labels"]["mc-reason"], "pre-restore")
        self.assertEqual(step(), "wait")                       # ...and nothing happens until it's READY
        self.assertEqual(step(), "wait")
        self.assertIsNotNone(self.cloud.disk)
        self.assertFalse(self.cloud.did("/detachDisk"))
        self.cloud.snaps[pre]["status"] = "READY"
        self.assertEqual(step(), "wait")                       # detach
        self.assertTrue(self.cloud.did("/detachDisk"))
        self.assertEqual(step(), "wait")                       # delete
        self.assertIsNone(self.cloud.disk)
        self.assertEqual(self.post({"action": "snapshot", "reason": "manual"})[1]["error"], "restore_running")
        self.assertEqual(step(), "wait")                       # recreate from the chosen snapshot
        self.assertTrue(self.cloud.disk["sourceSnapshot"].endswith("/" + target))
        self.assertEqual(self.cloud.disk["sizeGb"], "20")
        self.assertEqual(step(), "wait")                       # attach
        self.assertEqual(step(), "done")
        self.assertEqual(self.cloud.snaps[target]["labels"]["mc-restore"], "done")
        self.assertTrue(any(d["deviceName"] == "world" for d in self.cloud.inst["disks"]))
        self.assertEqual(len(self.cloud.did("/createSnapshot")), 1)
        self.assertEqual(len([c for c in self.cloud.calls if c[0] == "DELETE"]), 1)
        self.assertEqual(t(self.now)["took"], None)            # and no spurious backup afterwards

    def test_tick_carries_a_restore_through(self):
        target = self.request_restore()
        self.cloud.inst["status"] = "TERMINATED"
        self.assertEqual(self.post({"action": "tick"})[1], {"ok": True, "restore": "done"})
        self.assertTrue(self.cloud.disk["sourceSnapshot"].endswith("/" + target))
        self.assertEqual(self.reasons(), ["pre-restore", "shutdown"])

    def test_restoring_the_same_backup_twice_replaces_the_disk_again(self):
        target = self.request_restore()
        self.cloud.inst["status"] = "TERMINATED"
        self.post({"action": "tick"})
        self.cloud.disk["creationTimestamp"] = iso(self.now - 3600)     # that restore was an hour ago
        self.cloud.snaps[target]["creationTimestamp"] = iso(self.now - DAY)
        self.assertEqual(self.post({"action": "restore", "name": target})[1], {"ok": True})
        self.cloud.snaps[target]["labels"]["mc-restore-at"] = str(self.now + 5)
        deletes = len([c for c in self.cloud.calls if c[0] == "DELETE"])
        self.assertEqual(self.post({"action": "tick"})[1]["restore"], "done")
        self.assertEqual(len([c for c in self.cloud.calls if c[0] == "DELETE"]), deletes + 1)

    def test_a_restore_that_never_started_is_dropped_with_the_disk_untouched(self):
        target = snap(self.b, self.now - DAY, "shutdown", restore="pending", restore_at=self.now - 3 * HOUR)
        self.cloud.add(target)
        self.assertEqual(self.post({"action": "tick"})[1]["restore"], "failed")
        self.assertEqual(self.cloud.snaps[target["name"]]["labels"]["mc-restore"], "failed")
        self.assertIsNotNone(self.cloud.disk)
        self.assertFalse(self.cloud.did("/detachDisk") or self.cloud.did("/stop"))

    def test_a_half_done_restore_is_finished_however_old(self):
        target = snap(self.b, self.now - DAY, "shutdown", restore="pending", restore_at=self.now - 3 * HOUR)
        self.cloud.add(target)
        self.cloud.disk, self.cloud.inst["status"] = None, "TERMINATED"
        self.cloud.inst["disks"] = [{"deviceName": "boot"}]
        self.assertEqual(self.post({"action": "tick"})[1]["restore"], "done")
        self.assertIsNotNone(self.cloud.disk)


# --------------------------------------------------------------------------- the agent

VANILLA = "[12:00:00] [Server thread/INFO]: "
FORGE = "[24Dec2026 12:00:00.123] [Server thread/INFO] [net.minecraft.server.MinecraftServer/]: "


class AgentChat(unittest.TestCase):
    def setUp(self):
        self.a = load_agent()
        self.tmp = tempfile.TemporaryDirectory()
        self.log = os.path.join(self.tmp.name, "latest.log")
        self.said, self.fixed = [], []
        self.a.rcon = lambda action, arg: self.said.append((action, arg)) or True
        self.a.rcon_fixed = lambda cmd: self.fixed.append(cmd) or True
        self.a.put_guest = lambda key, value: True
        self.w = self.a.BackupWatch(self.log, os.path.join(self.tmp.name, "marker"))
        self.w.set_ops([{"name": "OpName", "op": True}, {"name": "Friend_1", "op": False}])

    def tearDown(self):
        self.tmp.cleanup()

    def test_exact_match_from_an_operator_only(self):
        for line in (VANILLA + "<OpName> !backup", FORGE + "<opname> !backup", VANILLA + "[Not Secure] <OpName> !backup",
                     "[12:00:00 INFO]: <OpName> !backup"):                # Paper
            self.assertTrue(self.a.CHAT_BACKUP_RE.fullmatch(line), line)
        for line in (
            VANILLA + "<OpName> !backup now",
            VANILLA + "<OpName>  !backup",
            VANILLA + "<OpName> !backup\n",
            VANILLA + "<Friend_1> hi <OpName> !backup",                  # someone quoting an operator
            VANILLA + "[Server] <OpName> !backup",                       # /say
            VANILLA + "* OpName <OpName> !backup",                       # /me
            VANILLA + "[OpName: <OpName> !backup]",
            "[12:00:00] [Async Chat Thread - #1/INFO]: <OpName> !backup",
            "[12:00:00] [Server thread/WARN]: <OpName> !backup",
            "<OpName> !backup",
            "[12:00:00 WARN]: <OpName> !backup",
            "[12:00:00 INFO]: [Not Secure] hi <OpName> !backup",
            VANILLA + "<[Admin] OpName> !backup",
        ):
            self.assertFalse(self.a.CHAT_BACKUP_RE.fullmatch(line), line)

    def test_operator_gets_a_backup_and_fixed_replies(self):
        self.w.handle_line(VANILLA + "<Friend_1> !backup", 1000)
        self.assertEqual((self.w.req, self.said), (0, []))                # not an operator: nothing at all
        self.w.handle_line(VANILLA + "<opname> !backup", 1000)
        self.assertEqual((self.w.req, self.w.chg), (1000, 1000))
        self.assertEqual(self.fixed, ["save-all flush"])
        self.assertEqual(self.said, [("say", self.a.SAY_BACKUP_OK)])
        self.w.handle_line(VANILLA + "<OpName> !backup", 1100)            # within 10 minutes
        self.w.handle_line(VANILLA + "<OpName> !backup", 1101)            # ...and the reply isn't spammed either
        self.assertEqual(self.w.req, 1000)
        self.assertEqual(self.said[1:], [("say", self.a.SAY_BACKUP_WAIT)])
        self.w.handle_line(VANILLA + "<OpName> !backup", 1000 + self.a.CHAT_COOLDOWN)
        self.assertEqual(self.w.req, 1000 + self.a.CHAT_COOLDOWN)

    def test_a_join_moves_the_marker_and_it_survives_a_restart(self):
        self.w.handle_line(VANILLA + "Friend_1 joined the game", 2000)
        self.w.handle_line(VANILLA + "<Friend_1> Friend_1 joined the game", 3000)   # chat, not a join
        self.assertEqual(self.w.chg, 2000)
        self.assertEqual(self.a.BackupWatch(self.log, os.path.join(self.tmp.name, "marker")).chg, 2000)

    def test_log_is_followed_without_replaying_old_lines(self):
        with open(self.log, "w") as f:
            f.write(VANILLA + "<OpName> !backup\n")
        self.assertEqual(self.w.read_lines(), [])                         # there before the agent started
        with open(self.log, "a") as f:
            f.write(VANILLA + "one\n" + VANILLA + "part")
        self.assertEqual(self.w.read_lines(), [VANILLA + "one"])
        with open(self.log, "a") as f:
            f.write("ial\r\n")
        self.assertEqual(self.w.read_lines(), [VANILLA + "partial"])
        os.remove(self.log)
        self.assertEqual(self.w.read_lines(), [])
        with open(self.log, "w") as f:                                    # the server rotated its log
            f.write(VANILLA + "fresh\n")
        self.assertEqual(self.w.read_lines(), [VANILLA + "fresh"])

    def test_log_must_be_a_real_file_in_a_real_folder(self):
        """The container owns the logs folder: a symlink or FIFO planted there is never read."""
        other = os.path.join(self.tmp.name, "elsewhere.log")
        with open(other, "w") as f:
            f.write("")
        os.symlink(other, self.log)
        self.w.read_lines()
        with open(other, "a") as f:
            f.write(VANILLA + "<OpName> !backup\n")
        self.assertEqual(self.w.read_lines(), [])                          # a symlinked file
        os.remove(self.log)
        os.mkfifo(self.log)
        self.assertEqual(self.w.read_lines(), [])                          # a FIFO: refused, and never blocks
        os.remove(self.log)
        real = os.path.join(self.tmp.name, "real")
        os.mkdir(real)
        with open(os.path.join(real, "latest.log"), "w") as f:
            f.write("")
        link = os.path.join(self.tmp.name, "logs")
        os.symlink(real, link)
        w = self.a.BackupWatch(os.path.join(link, "latest.log"), os.path.join(self.tmp.name, "m2"))
        w.read_lines()
        with open(os.path.join(real, "latest.log"), "a") as f:
            f.write(VANILLA + "<OpName> !backup\n")
        self.assertEqual(w.read_lines(), [])                               # a symlinked folder

    def test_tail_of_an_overlong_line_is_never_a_line(self):
        open(self.log, "w").close()
        self.w.read_lines()
        with open(self.log, "a") as f:
            f.write("x" * 5000)
        self.assertEqual(self.w.read_lines(), [])
        with open(self.log, "a") as f:   # the long line goes on, and ends in what looks like a chat line
            f.write("y" + VANILLA + "<OpName> !backup\n" + VANILLA + "next\n")
        self.assertEqual(self.w.read_lines(), [VANILLA + "next"])

    def test_publish(self):
        sent = []
        self.a.put_guest = lambda key, value: sent.append((key, value)) or True
        self.w.mark_changed(4000)
        self.w.publish()
        self.w.publish()                                                  # nothing new: nothing sent
        self.assertEqual([(k, v["chg"], v["req"]) for k, v in sent], [("backup", 4000, 0)])
        self.assertIsNotNone(load_main().backups.clean_marker(sent[0][1]))


class AgentExport(unittest.TestCase):
    URL = ("https://storage.googleapis.com/mc-world-exports-ab12/exports/world-20270115-080000-0123456789abcdef.zip"
           "?X-Goog-Algorithm=GOOG4-RSA-SHA256&X-Goog-Credential=page%40p.iam.gserviceaccount.com%2F20270115"
           "&X-Goog-Signature=abcdef")

    def setUp(self):
        self.a = load_agent()
        self.tmp = tempfile.TemporaryDirectory()
        self.mnt = self.tmp.name
        self.data = os.path.join(self.mnt, "data")
        os.makedirs(os.path.join(self.data, "world", "region"))
        for rel, text in (("world/level.dat", "L"), ("world/region/r.0.0.mca", "R" * 5000), ("world/session.lock", "x")):
            with open(os.path.join(self.data, rel), "w") as f:
                f.write(text)
        os.makedirs(os.path.join(self.data, "world_nether"))
        with open(os.path.join(self.data, "world_nether", "n.dat"), "w") as f:
            f.write("N")
        with open(os.path.join(self.mnt, "secret"), "w") as f:
            f.write("not for the zip")
        os.symlink(os.path.join(self.mnt, "secret"), os.path.join(self.data, "world", "link.dat"))
        os.symlink(self.mnt, os.path.join(self.data, "world", "linkdir"))
        self.a.MNT, self.a.DATA = self.mnt, self.data
        self.a.EXPORT_DIR = os.path.join(self.mnt, ".mc-exports")
        self.a.BUSY = os.path.join(self.mnt, "busy")
        self.fixed, self.states, self.uploaded = [], [], []
        self.a.container_running = lambda: True
        self.a.rcon_fixed = lambda cmd: self.fixed.append(cmd) or True
        self.exp = {"id": "0123456789abcdef", "url": self.URL, "max_bytes": 10**9, "world": "world"}

    def tearDown(self):
        self.tmp.cleanup()

    def req(self, **over):
        return json.dumps({"v": 1, "id": "0123456789abcdef", "world": "world", "url": self.URL, "max_bytes": 10**9, **over})

    def test_request_is_strictly_validated(self):
        self.assertEqual(self.a.parse_export(self.req())["id"], "0123456789abcdef")
        for over in (
            {"url": self.URL.replace("https://storage.googleapis.com", "https://evil.example")},
            {"url": self.URL.replace("https://", "http://")},
            {"url": self.URL.replace("storage.googleapis.com", "storage.googleapis.com.evil.example")},
            {"url": self.URL.replace("storage.googleapis.com/", "storage.googleapis.com@evil.example/")},
            {"url": self.URL.replace("/exports/", "/other/")},
            {"url": self.URL.replace("/exports/", "/exports/../")},
            {"url": self.URL + "\n"},
            {"url": self.URL + " x"},
            {"url": self.URL + "#frag"},
            {"id": "0123456789abcdee"},                      # the URL is for another export
            {"id": "../../etc/passwd"},
            {"world": "../x"},
            {"max_bytes": -1}, {"max_bytes": True}, {"max_bytes": "5"},
            {"v": 2},
        ):
            self.assertIsNone(self.a.parse_export(self.req(**over)), over)
        for raw in ("", "not json", "[]", None):
            self.assertIsNone(self.a.parse_export(raw))

    def run_export(self, **over):
        def upload(path, url, max_bytes, touch=None):
            with zipfile.ZipFile(path) as z:
                self.uploaded.append((sorted(z.namelist()), url, max_bytes))
            return self.upload_ok
        self.upload_ok = True
        self.a.upload_zip = upload
        return self.a.do_export(dict(self.exp, **over), {"world": "world"}, self.states.append)

    def test_zips_the_world_only_and_cleans_up(self):
        self.assertEqual(self.run_export(), "done")
        names, url, _ = self.uploaded[0]
        self.assertEqual(names, ["world/level.dat", "world/region/r.0.0.mca", "world_nether/n.dat"])
        self.assertEqual(url, self.URL)
        self.assertEqual(self.states, ["zipping", "uploading"])
        self.assertEqual(self.fixed, ["save-off", "save-all flush", "save-on"])
        self.assertFalse(os.path.exists(self.a.EXPORT_DIR))
        self.assertFalse(os.path.exists(self.a.BUSY))

    def test_failures_are_fixed_codes_and_saving_is_always_turned_back_on(self):
        self.assertEqual(self.run_export(world="other"), "failed")           # not the world that's running
        self.assertEqual(self.run_export(max_bytes=10), "too_big")
        self.assertEqual(self.fixed, [])
        self.a.EXPORT_SPARE = 10**18
        self.assertEqual(self.run_export(), "no_space")
        self.a.EXPORT_SPARE = 0

        def broken(*a, **k):
            raise OSError("disk error")
        real, self.a.zip_world = self.a.zip_world, broken
        self.assertEqual(self.run_export(), "failed")
        self.assertEqual(self.fixed, ["save-off", "save-all flush", "save-on"])
        self.a.zip_world = real
        self.run_export()
        self.upload_ok = False
        self.a.upload_zip = lambda *a, **k: False
        self.assertEqual(self.a.do_export(self.exp, {"world": "world"}, self.states.append), "failed")
        self.assertFalse(os.path.exists(self.a.EXPORT_DIR))
        for state in ("zipping", "uploading", "done", "failed", "no_space", "too_big"):
            self.assertIn(state, self.a.EXPORT_STATES)

    def test_export_thread_always_ends_in_a_final_state_and_leaves_a_switch_alone(self):
        self.a.report_again = lambda: self.states.append(dict(self.a._export))
        self.a.do_export = lambda exp, applied, set_state: (_ for _ in ()).throw(RuntimeError("boom"))
        self.a.run_export(self.exp, {"world": "world"})
        self.assertEqual(self.states[-1], {"id": self.exp["id"], "state": "failed"})
        a = load_agent()                                                   # a switch holds BUSY: export keeps it
        a.MNT, a.DATA, a.EXPORT_DIR, a.BUSY = self.mnt, self.data, self.a.EXPORT_DIR, self.a.BUSY
        a.container_running = lambda: False
        a.upload_zip = lambda *x, **k: True
        a._switching = True
        self.assertEqual(a.do_export(self.exp, {"world": "world"}, lambda s: None), "done")
        self.assertTrue(os.path.exists(a.BUSY))

    def test_fixed_commands_only(self):
        a = load_agent()
        with self.assertRaises(AssertionError):
            a.rcon_fixed("stop")
        with self.assertRaises(AssertionError):
            a.rcon_fixed("save-all flush; stop")


class Parity(unittest.TestCase):
    def test_page_and_agent_agree(self):
        a, m = load_agent(), load_main()
        self.assertEqual(a.EXPORT_STATES, m.EXPORT_STATES)
        self.assertEqual(a.EXPORT_ID_RE.pattern, m.backups.EXPORT_ID_RE.pattern)
        self.assertEqual(a.CHAT_COOLDOWN, m.CHAT_COOLDOWN)
        self.assertEqual(a.NAME_RE.pattern, m.backups.NAME_RE.pattern)
        url = m.backups.signed_url(lambda p: b"\x00" * 256, "mc-start-page@some-project.iam.gserviceaccount.com",
                                   "mc-world-exports-ab12cd34", m.backups.export_object("a-world", "f" * 16, NOW),
                                   "PUT", 3600, NOW, headers={"x-goog-content-length-range": "0,20000000000"})
        self.assertTrue(a.EXPORT_URL_RE.fullmatch(url), url)


if __name__ == "__main__":
    unittest.main()
