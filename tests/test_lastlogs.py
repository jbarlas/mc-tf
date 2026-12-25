"""The last sessions' logs: saved by the backup function while the VM runs, shown while it is off."""

import copy
import json
import os
import re
import time
import unittest
from datetime import datetime, timezone

from helpers import FakeCompute, FakeRequest, ROOT, id_token, load_main

from helpers import FRIEND, OWNER  # the same key; OWNER is also signed in as the owner (helpers.Caller)

GCS = "https://storage.googleapis.com"


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def tail(at, *texts):
    rows = [["mc", "info", t] for t in texts or ("Done (3.2s)!",)] + [["agent", "info", "applied settings"]]
    return {"v": 1, "at": int(at), "lines": rows}


class FakeCloud:
    """One VM with a log tail, and the logs bucket."""

    def __init__(self, main, status="RUNNING"):
        self.main, self.calls = main, []
        self.start = int(time.time()) - 3600
        self.status, self.tail, self.objects = status, None, {}

    def __call__(self, method, url, timeout=15, **kw):
        self.calls.append((method, url, kw.get("params")))
        if url.endswith("/instances/mc"):
            return {"status": self.status, "lastStartTimestamp": iso(self.start)}
        if url.endswith("/getGuestAttributes?variableKey=mc%2Fwaypoints"):
            raise self.main.NotFound("none")   # the game's waypoint list: tests/test_waypoints.py
        if "/getGuestAttributes" in url:
            assert url.endswith("?variableKey=mclog%2Ftail")
            if self.tail is None:
                raise self.main.NotFound("none")
            return {"variableValue": self.tail if isinstance(self.tail, str) else json.dumps(self.tail)}
        if url == f"{GCS}/upload/storage/v1/b/logs-bkt/o":
            assert method == "POST" and kw["params"]["uploadType"] == "media"
            assert re.fullmatch(r"logs/(index|session-[0-9]+)\.json", kw["params"]["name"])
            self.objects[kw["params"]["name"]] = kw["data"]
            return {}
        if url.startswith(f"{GCS}/storage/v1/b/logs-bkt/o/logs%2F"):
            name = "logs/" + url.rsplit("%2F", 1)[1]
            if name not in self.objects:
                raise self.main.NotFound("no object")
            if method == "DELETE":
                del self.objects[name]
                return {}
            assert method == "GET" and kw["params"] == {"alt": "media"}
            return json.loads(self.objects[name])
        raise AssertionError(f"unexpected call {method} {url}")

    def writes(self):
        return [c[2]["name"] for c in self.calls if c[0] == "POST"]


class Saving(unittest.TestCase):
    def setUp(self):
        self.main = load_main(DISK="minecraft-world", LOGS_BUCKET="logs-bkt")
        self.cloud = FakeCloud(self.main)
        self.main._api = self.cloud
        self.now = int(time.time())

    def post(self, body):
        out, code, _ = self.main.backup(FakeRequest("POST", "/", body=body))
        return code, json.loads(out)

    def session(self, start):
        return json.loads(self.cloud.objects[f"logs/session-{start}.json"])

    def test_saves_the_tail_once_per_change_cleaned(self):
        self.assertEqual(self.post({"action": "savelogs"}), (200, {"ok": True, "saved": False}))   # no report yet
        self.cloud.tail = tail(self.now, "Steve[/203.0.113.9:51234] logged in", "\x1b[31mred\x1b[0m")
        self.cloud.tail["lines"].append(["page", "info", "not a VM source"])
        self.assertEqual(self.post({"action": "savelogs"})[1], {"ok": True, "saved": True})
        doc = self.session(self.cloud.start)
        self.assertEqual((doc["v"], doc["start"], doc["at"]), (1, self.cloud.start, self.now))
        self.assertEqual(doc["lines"], [["mc", "info", "Steve[/[ip]] logged in"], ["mc", "info", "red"],
                                        ["agent", "info", "applied settings"]])      # server and agent, IPs gone
        self.assertNotIn("203.0.113.9", self.cloud.objects[f"logs/session-{self.cloud.start}.json"].decode())
        self.assertEqual(json.loads(self.cloud.objects["logs/index.json"])["sessions"], [self.cloud.start])
        self.assertEqual(self.post({"action": "savelogs"})[1]["saved"], False)        # unchanged: nothing written
        self.assertEqual(len(self.cloud.writes()), 2)
        self.cloud.tail = tail(self.now + 60, "Done", "Stopping server")
        self.cloud.status = "STOPPING"                                                # the end of a session counts
        self.assertEqual(self.post({"action": "savelogs"})[1]["saved"], True)
        self.assertEqual(self.session(self.cloud.start)["lines"][1][2], "Stopping server")
        self.assertEqual(self.cloud.writes().count("logs/index.json"), 1)             # the index only when it's new

    def test_nothing_is_read_or_written_while_the_vm_is_off(self):
        for status in ("TERMINATED", "STAGING", "PROVISIONING"):
            self.cloud.status, self.cloud.calls = status, []
            self.cloud.tail = tail(self.now)
            self.assertEqual(self.post({"action": "savelogs"})[1]["saved"], False)
            self.assertEqual(len(self.cloud.calls), 1)                                # one instances.get

    def test_a_tail_from_before_this_boot_or_a_bad_one_is_not_saved(self):
        for bad in (tail(self.cloud.start - 5), "not json", "x" * 300000, {"v": 2, "at": self.now, "lines": []},
                    {"v": 1, "at": self.now, "lines": []}):
            self.cloud.tail = bad
            self.assertEqual(self.post({"action": "savelogs"}), (200, {"ok": True, "saved": False}), str(bad)[:30])
        self.assertEqual(self.cloud.objects, {})

    def test_keeps_the_last_three_sessions(self):
        starts = []
        for i in range(5):
            self.cloud.start = self.now - 5000 + i * 1000
            starts.append(self.cloud.start)
            self.cloud.tail = tail(self.cloud.start + 10, f"session {i}")
            self.assertTrue(self.post({"action": "savelogs"})[1]["saved"])
        self.assertEqual(json.loads(self.cloud.objects["logs/index.json"])["sessions"], starts[:1:-1])
        self.assertEqual(sorted(self.cloud.objects), sorted(["logs/index.json"] + [f"logs/session-{s}.json" for s in starts[2:]]))
        code, out = self.post({"action": "logs"})
        self.assertEqual((code, out["session"]["start"], out["session"]["lines"][0][2]), (200, starts[4], "session 4"))
        self.assertEqual(self.post({"action": "logs", "before": starts[4]})[1]["session"]["start"], starts[3])
        self.assertIsNone(self.post({"action": "logs", "before": starts[2]})[1]["session"])
        for bad in ("1", -1, 1.5, True, [1], {"a": 1}):
            self.assertEqual(self.post({"action": "logs", "before": bad})[0], 400, bad)

    def test_stored_objects_are_not_trusted_either(self):
        self.cloud.objects["logs/index.json"] = json.dumps({"sessions": ["../x", 7, True, 5, None, 2**50]}).encode()
        self.cloud.objects["logs/session-7.json"] = b'{"v":1,"at":9,"lines":[["mc","info","\\u001b[31mhi 10.0.0.1"],["x","y","z"]]}'
        self.cloud.objects["logs/session-5.json"] = b'[1,2]'
        out = self.post({"action": "logs"})[1]["session"]
        self.assertEqual(out, {"v": 1, "start": 7, "at": 9, "lines": [["mc", "info", "hi [ip]"]]})
        self.assertIsNone(self.post({"action": "logs", "before": 7})[1]["session"])   # 5 isn't a log; nothing else read
        gets = [c[1] for c in self.cloud.calls if c[0] == "GET"]
        self.assertTrue(all(re.fullmatch(GCS + r"/storage/v1/b/logs-bkt/o/logs%2F(index|session-[0-9]+)\.json", u) for u in gets))

    def test_off_without_a_bucket_and_a_storage_error_fails_the_job_run(self):
        main = load_main(DISK="minecraft-world")
        main._api = self.cloud
        out, code, _ = main.backup(FakeRequest("POST", "/", body={"action": "savelogs"}))
        self.assertEqual((code, json.loads(out), self.cloud.calls), (200, {"ok": True, "saved": False}, []))
        out, code, _ = main.backup(FakeRequest("POST", "/", body={"action": "logs"}))
        self.assertEqual((code, json.loads(out)), (200, {"ok": True, "session": None}))

        def broken(method, url, timeout=15, **kw):
            if method == "POST":
                raise self.main.ComputeError("HTTP 403")
            return self.cloud(method, url, timeout, **kw)
        self.cloud.tail = tail(self.now)
        self.main._api = broken
        self.assertEqual(self.post({"action": "savelogs"}), (500, {"ok": False, "error": "failed"}))


class Page(unittest.TestCase):
    def setUp(self):
        self.main = load_main(BACKUP_URL="https://backup.example")
        self.main.ping_cached = lambda host, port: None
        self.api = FakeCompute(self.main)                      # TERMINATED
        self.main._api = self.api
        self.asked, self.answer = [], {"ok": True, "session": None}

        def call_backup(action, timeout=30, **args):
            self.asked.append((action, args))
            if isinstance(self.answer, Exception):
                raise self.answer
            return copy.deepcopy(self.answer)
        self.main.call_backup = call_backup

    def get(self, key=OWNER, signed_in=True, args=None, gtoken=None):
        gtoken = gtoken or (id_token() if key is OWNER and signed_in else None)
        out, code, _ = self.main.page(FakeRequest("GET", "/api/logs", key, gtoken=gtoken, args=args))
        return code, json.loads(out)

    def saved(self, start=1000, at=2000):
        return {"v": 1, "start": start, "at": at, "extra": "x",
                "lines": [["mc", "info", "bye from 203.0.113.9"], ["agent", "info", "stopped"], ["page", "info", "spoof"]]}

    def test_asleep_shows_the_last_session_cleaned_again(self):
        self.answer = {"ok": True, "session": self.saved()}
        code, body = self.get()
        self.assertEqual((code, body["running"], body["live"]), (200, False, False))
        self.assertEqual(body["last"], {"start": 1000, "at": 2000,
                                        "lines": [["mc", "info", "bye from [ip]"], ["agent", "info", "stopped"]]})
        self.assertEqual(self.asked, [("logs", {})])
        self.get()
        self.assertEqual(len(self.asked), 1)                                           # cached for half a minute

    def test_only_staff_and_nothing_is_asked_for_anyone_else(self):
        self.answer = {"ok": True, "session": self.saved()}
        for gtoken in (None, id_token(sig="bad"), id_token(email="someone@example.com")):
            out, code, _ = self.main.page(FakeRequest("GET", "/api/logs", FRIEND, gtoken=gtoken))
            self.assertEqual((code, "last" in json.loads(out)), (403, False))
        self.assertEqual(self.get("wrong")[0], 404)
        self.assertEqual(self.asked, [])
        saved, self.main.PERMS["logs"] = self.main.PERMS["logs"], ()
        try:
            self.assertEqual(self.get()[0], 403)
        finally:
            self.main.PERMS["logs"] = saved
        self.assertEqual(self.asked, [])

    def test_bad_answers_and_failures_show_nothing(self):
        for bad in (None, "x", [], {"v": 1, "at": 5, "lines": [["mc", "info", "no start"]]},
                    {"v": 1, "start": "7", "at": 5, "lines": [["mc", "info", "x"]]}, {"v": 1, "start": 7, "at": 5, "lines": []}):
            self.main._last_logs.clear()
            self.answer = {"ok": True, "session": bad}
            self.assertIsNone(self.get()[1]["last"], bad)
        self.main._last_logs.clear()
        self.answer = self.main.BackupError("down")
        code, body = self.get()
        self.assertEqual((code, body["last"]), (200, None))

    def test_running_is_live_unless_the_previous_session_is_asked_for(self):
        self.api.inst["status"] = "RUNNING"
        self.api.inst["lastStartTimestamp"] = iso(5000)
        self.answer = {"ok": True, "session": self.saved()}
        code, body = self.get()
        self.assertEqual((body["last"], body["started"], self.asked), (None, 5000, []))
        for args in ({"prev": "0"}, {"prev": "true"}, {"prev": ["1"]}):
            self.assertIsNone(self.get(args=args)[1]["last"])
        self.assertEqual(self.asked, [])
        body = self.get(args={"prev": "1"})[1]
        self.assertEqual((body["last"]["start"], self.asked), (1000, [("logs", {"before": 5000})]))

    def test_a_tail_from_an_earlier_boot_is_not_shown_as_this_one(self):
        self.api.inst["status"] = "RUNNING"
        self.api.inst["lastStartTimestamp"] = iso(time.time() - 30)
        self.main._logs_cache[1] = {"at": int(time.time()) - 4000, "lines": [["mc", "info", "old session"]]}
        self.main._guest_cache[0] = time.time()                                        # no fresh read this window
        body = self.get()[1]
        self.assertEqual(([r for r in body["lines"] if r[0] != "page"], body["at"]), ([], None))


class Source(unittest.TestCase):
    def test_viewer_loading_state_and_text_only(self):
        with open(os.path.join(ROOT, "functions", "static", "app.js")) as f:
            js = f.read()
        part = js.split("logs (owner, read only)")[1].split("// ---------------------------------------------------------------- help")[0]
        self.assertNotIn("innerHTML", part)
        self.assertIn('"loading logs"', part)
        self.assertNotIn("textContent = \"\"", part)       # the panel is never emptied and rebuilt
        self.assertEqual(part.count("replaceChildren"), 1)  # one swap, only when the lines aren't a continuation
        self.assertIn('"/api/logs" + (prev ? "?prev=1" : "")', part)
        self.assertIn('"last session"', part)

    def test_terraform_scopes_the_grant_and_the_lifecycle(self):
        with open(os.path.join(ROOT, "backup.tf")) as f:
            tf = f.read()
        role = tf.split('resource "google_project_iam_custom_role" "log_objects"')[1].split("\n}\n")[0]
        self.assertEqual(sorted(re.findall(r'"(storage\.[a-zA-Z.]+)"', role)),
                         ["storage.objects.create", "storage.objects.delete", "storage.objects.get"])
        member = tf.split('resource "google_storage_bucket_iam_member" "backup_logs"')[1].split("\n}\n")[0]
        self.assertIn("/objects/logs/", member)
        self.assertIn("google_service_account.backup.email", member)
        self.assertEqual(len(re.findall(r'matches_prefix\s*=\s*\["(?:exports|logs)/"\]', tf)), 2)
        self.assertEqual(len(re.findall(r'type = "Delete"', tf)), 2)   # no Delete rule without a prefix


if __name__ == "__main__":
    unittest.main()
