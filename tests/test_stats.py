"""Usage stats: the agent's log ledger, the page's validation of its report, and who may see what."""

import gzip
import json
import os
import tempfile
import time
import unittest

from helpers import FakeCompute, FakeRequest, id_token, load_agent, load_main

from helpers import FRIEND, OWNER  # the same key; OWNER is also signed in as the owner (helpers.Caller)
T0 = 1798070400  # 2026-12-24 00:00:00 UTC
V = "[12:00:00] [Server thread/INFO]: "


class LogLines(unittest.TestCase):
    def setUp(self):
        self.a = load_agent()

    def match(self, line):
        m = self.a.JOIN_RE.fullmatch(line)
        return (m.group(1), m.group(2)) if m else None

    def test_formats(self):
        self.assertEqual(self.match(V + "Steve joined the game"), ("Steve", "joined"))
        self.assertEqual(self.match(V + "a_B9 left the game"), ("a_B9", "left"))
        self.assertEqual(self.match("[24Dec2026 12:00:00.123] [Server thread/INFO] [net.minecraft.server.MinecraftServer/]: "
                                    "Steve joined the game"), ("Steve", "joined"))
        self.assertEqual(self.match("[12:00:00 INFO]: Steve left the game"), ("Steve", "left"))
        self.assertEqual(self.match(V + "NewName (formerly known as OldName) joined the game"), ("NewName", "joined"))

    def test_chat_and_odd_lines_never_count(self):
        for line in (
            V + "<Steve> Alex joined the game",
            V + "[Not Secure] <Steve> Alex joined the game",
            V + "[Steve] Alex joined the game",
            V + "* Steve joined the game",
            V + "[Server] Alex joined the game",
            "[12:00:00] [Async Chat Thread - #1/INFO]: Alex joined the game",
            "[12:00:00] [Server thread/WARN]: Alex joined the game",
            V + "Alex joined the game ",
            V + "Alex joined the game\n",
            " " + V + "Alex joined the game",
            "x" + V + "Alex joined the game",
            V + "ab joined the game",
            V + "seventeen_chars_x joined the game",
            V + "<b>x</b> joined the game",
            V + "Al ex joined the game",
            V + "Alex joined the game" + V + "Evil joined the game",
            V + "Named entity Wolf['Alex joined the game'/12] died",
            V + "Alex[/203.0.113.9:5555] logged in with entity id 1",
            V + "Alex lost connection: Disconnected",
            V + "Alex (formerly known as <b>) joined the game",
            V + "Alex (formerly known as Old) (formerly known as Older) joined the game",
            "Alex joined the game",
        ):
            self.assertIsNone(self.match(line), line)


class Ledger(unittest.TestCase):
    def setUp(self):
        self.a = load_agent()
        self.tmp = tempfile.TemporaryDirectory()
        self.log = os.path.join(self.tmp.name, "latest.log")
        self.led = self.a.new_ledger()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, *lines, mode="a"):
        with open(self.log, mode) as f:
            f.write("".join(lines))

    def tick(self, now, dt=20, run="run-2026-12-24T00:00:00Z"[4:]):
        return self.a.stats_tick(self.led, now, dt, self.log, run=run)

    def test_sessions_and_play_time(self):
        self.write("[12:00:00] [Server thread/INFO]: Starting minecraft server version 1.20.1\n",
                   V + "Steve joined the game\n", V + "<Steve> Alex joined the game\n")
        self.assertEqual(self.tick(T0, 0), [("Steve", "joined")])
        self.assertEqual(self.tick(T0 + 20), [])
        self.write(V + "Alex joined the game\n", V + "Steve left the ga")  # the last line isn't finished yet
        self.assertEqual(self.tick(T0 + 40), [("Alex", "joined")])
        self.write("me\n")
        self.assertEqual(self.tick(T0 + 60), [("Steve", "left")])
        s = self.a.stats_summary(self.led, T0 + 60)
        self.assertEqual(s["online"], ["Alex"])
        self.assertEqual([(p["name"], p["online"], p["total"], p["week"], p["sessions"]) for p in s["players"]],
                         [("Alex", True, 30, 30, 1), ("Steve", False, 50, 50, 1)])  # half of the interval they came or went in
        self.assertEqual((s["month_seconds"], s["spark"][-1], s["day"], len(s["spark"])), (60, 2, "2026-12-24", 14))

    def test_agent_restart_does_not_count_twice(self):
        self.write("[12:00:00] [Server thread/INFO]: Starting\n", V + "Steve joined the game\n")
        self.tick(T0, 0)
        path = os.path.join(self.tmp.name, "mc-stats.json")
        with open(path, "w") as f:
            json.dump(self.led, f)
        self.led = self.a.load_ledger(path)  # a new agent process, same server run
        self.assertEqual(self.led["run"], "2026-12-24T00:00:00Z")
        self.assertEqual(self.tick(T0 + 30, 0), [])
        self.assertEqual(list(self.led["open"]), ["steve"])
        self.assertEqual(self.led["players"]["steve"]["sessions"], 1)

    def roll_over(self, name="2026-12-24-1.log.gz"):
        """What log4j does at midnight and at startup: latest.log becomes <date>-<n>.log.gz."""
        with open(self.log, "rb") as f, gzip.open(os.path.join(self.tmp.name, name), "wb") as z:
            z.write(f.read())
        os.remove(self.log)

    def test_a_server_restart_ends_every_session(self):
        self.write("[12:00:00] [Server thread/INFO]: Starting\n", V + "Steve joined the game\n")
        self.tick(T0, 0)
        self.tick(T0 + 20)
        self.write(V + "Alex joined the game\n")  # written just before the VM was preempted, never read
        self.roll_over()
        self.write("[13:00:00] [Server thread/INFO]: Starting\n")
        self.assertEqual(self.tick(T0 + 4000, 0, run="2026-12-24T01:06:40Z"), [])
        self.assertEqual(self.led["open"], {})
        self.assertNotIn("alex", self.led["players"])  # the old run's leftovers are not replayed
        self.assertEqual(self.led["players"]["steve"]["total"], 20)
        self.assertEqual(self.led["players"]["steve"]["last"], T0 + 20)
        self.led["open"]["steve"] = T0
        self.tick(T0 + 4020, run="")  # the container isn't running: nobody is online
        self.assertEqual(self.led["open"], {})

    def test_midnight_rollover_keeps_sessions_and_reads_the_old_file_to_its_end(self):
        self.write("[12:00:00] [Server thread/INFO]: Starting\n", V + "Steve joined the game\n",
                   V + "Alex joined the game\n")
        self.tick(T0, 0)
        self.tick(T0 + 20)
        # Written to the old file after our last look, then the server starts a new latest.log:
        self.write(V + "Alex left the game\n", V + "Zed_3 joined the game\n")
        with gzip.open(os.path.join(self.tmp.name, "2026-12-23-1.log.gz"), "wb") as z:
            z.write(b"[09:00:00] [Server thread/INFO]: Starting\n" + (V + "Ghost joined the game\n").encode())
        os.utime(os.path.join(self.tmp.name, "2026-12-23-1.log.gz"), (T0 - 90000, T0 - 90000))
        self.roll_over()
        self.write("[00:00:01] [Server thread/INFO]: Steve has made the advancement [Stone Age]\n")
        self.assertEqual(self.tick(T0 + 40), [("Alex", "left"), ("Zed_3", "joined")])
        self.assertEqual(sorted(self.led["open"]), ["steve", "zed_3"])  # same server run: still playing
        self.tick(T0 + 60)
        self.assertEqual(self.led["players"]["steve"]["total"], 60)
        self.write("[00:01:00] [Server thread/INFO]: Steve left the game\n")
        self.assertEqual(self.tick(T0 + 80), [("Steve", "left")])
        self.assertEqual(sorted(self.led["open"]), ["zed_3"])
        self.assertEqual(self.led["players"]["steve"]["sessions"], 1)
        self.assertNotIn("ghost", self.led["players"])

    def test_rollover_with_unknown_container_state_assumes_nothing(self):
        self.write("[12:00:00] [Server thread/INFO]: Starting\n", V + "Steve joined the game\n")
        self.tick(T0, 0)
        self.roll_over()
        self.write("[00:00:01] [Server thread/INFO]: hello\n")
        self.tick(T0 + 20, run=None)  # docker didn't answer
        self.assertEqual(list(self.led["open"]), ["steve"])

    def test_rolled_over_files_are_not_trusted(self):
        self.write("[12:00:00] [Server thread/INFO]: Starting\n")
        self.tick(T0, 0)
        os.remove(self.log)
        other = os.path.join(self.tmp.name, "other.gz")
        with gzip.open(other, "wb") as z:
            z.write(b"[12:00:00] [Server thread/INFO]: Starting\n" + (V + "Evil joined the game\n").encode())
        os.symlink(other, os.path.join(self.tmp.name, "2026-12-24-1.log.gz"))  # a symlink is never followed
        with open(os.path.join(self.tmp.name, "2026-12-24-2.log.gz"), "wb") as f:
            f.write(b"not gzip at all")
        with gzip.open(os.path.join(self.tmp.name, "2026-12-24-3.log.gz"), "wb") as z:  # another file's first line
            z.write(b"[11:00:00] [Server thread/INFO]: Starting\n" + (V + "Evil joined the game\n").encode())
        with gzip.open(os.path.join(self.tmp.name, "evil.log.gz"), "wb") as z:  # not a rollover name
            z.write(b"[12:00:00] [Server thread/INFO]: Starting\n" + (V + "Evil joined the game\n").encode())
        self.write("[00:00:01] [Server thread/INFO]: hello\n")
        self.assertEqual(self.tick(T0 + 20), [])
        self.assertEqual(self.led["players"], {})

    def test_logs_folder_must_not_be_a_symlink(self):
        real = os.path.join(self.tmp.name, "elsewhere")
        os.mkdir(real)
        with open(os.path.join(real, "latest.log"), "w") as f:
            f.write("[12:00:00] [Server thread/INFO]: Starting\n" + V + "Steve joined the game\n")
        os.symlink(real, os.path.join(self.tmp.name, "logs"))
        self.log = os.path.join(self.tmp.name, "logs", "latest.log")
        self.assertEqual(self.tick(T0, 0), [])
        self.assertEqual(self.led["players"], {})
        self.log = os.path.join(real, "latest.log")  # the same file through a real folder does count
        self.assertEqual(self.tick(T0, 0), [("Steve", "joined")])

    def test_ledger_write_is_flushed_to_disk(self):
        synced = []
        real = self.a.os.fsync
        self.a.os.fsync = lambda fd: synced.append(fd) or real(fd)
        try:
            self.a.write_atomic(os.path.join(self.tmp.name, "x.json"), "{}", 0o600)
        finally:
            self.a.os.fsync = real
        self.assertEqual(len(synced), 1)

    def test_log_must_be_a_regular_file(self):
        real = os.path.join(self.tmp.name, "real.log")
        with open(real, "w") as f:
            f.write("[12:00:00] [Server thread/INFO]: Starting\n" + V + "Steve joined the game\n")
        os.symlink(real, self.log)
        self.assertEqual(self.tick(T0, 0), [])
        os.remove(self.log)
        os.mkdir(self.log)
        self.assertEqual(self.tick(T0, 0), [])
        self.assertEqual(self.tick(T0, 0), [])
        self.assertEqual(self.led["players"], {})

    def test_long_lines_and_read_limit(self):
        self.write("[12:00:00] [Server thread/INFO]: Starting\n", "x" * 5000 + "\n", V + "Steve joined the game\n")
        self.assertEqual(self.a.read_log_events(self.led, self.log, limit=1000), [])
        got = []
        for _ in range(8):
            got += self.a.read_log_events(self.led, self.log, limit=1000)
        self.assertEqual(got, [("Steve", "joined")])

    def test_weeks_days_and_pruning(self):
        self.write("[12:00:00] [Server thread/INFO]: Starting\n", V + "Steve joined the game\n")
        self.tick(T0, 0)
        for day in range(60):
            self.tick(T0 + day * 86400 + 600, 600)
        now = T0 + 59 * 86400 + 600
        s = self.a.stats_summary(self.led, now)
        self.assertEqual((s["players"][0]["total"], s["players"][0]["week"]), (36000, 4200))
        self.assertEqual(len(self.led["players"]["steve"]["days"]), self.a.PLAYER_DAYS)
        self.assertEqual(len(self.led["days"]), self.a.SERVER_DAYS)
        self.assertEqual(s["month_seconds"], 600 * int(time.strftime("%d", time.gmtime(now))))

    def test_bounds(self):
        a = self.a
        for i in range(a.MAX_STAT_PLAYERS + 30):
            a.stats_event(self.led, f"Player_{i}", "joined", T0 + i)
            if i % 2:
                a.stats_event(self.led, f"Player_{i}", "left", T0 + i)
        self.assertEqual(len(self.led["players"]), a.MAX_STAT_PLAYERS)
        self.assertIn("player_0", self.led["open"])  # online players are never forgotten
        a.stats_event(self.led, "bad name", "joined", T0)
        a.stats_event(self.led, "Steve", "exploded", T0)
        self.assertNotIn("steve", self.led["players"])
        s = a.stats_summary(self.led, T0 + 999)
        self.assertLessEqual(len(json.dumps(s, separators=(",", ":"))), a.MAX_SUMMARY_BYTES)
        self.assertLessEqual(len(s["players"]), a.MAX_SUMMARY_PLAYERS)
        self.assertLessEqual(len(s["online"]), a.MAX_ONLINE)

    def test_ledger_file_is_revalidated(self):
        a = self.a
        self.assertEqual(a.clean_ledger("nope"), a.new_ledger())
        led = a.clean_ledger({"v": 1, "log": {"ino": -1, "off": "x", "head": "../../etc"},
                              "players": {"steve": {"name": "Steve", "total": 5, "days": {"2026-12-24": 5, "x": 1}},
                                          "evil": {"name": "<script>"}, "alex": {"name": "Steve"}},
                              "open": {"steve": 1, "ghost": 1}, "days": {"2026-12-24": {"up": True}, "bad": {}}})
        self.assertEqual((led["log"], led["run"]), ({"ino": 0, "off": 0, "head": ""}, ""))
        self.assertEqual(list(led["players"]), ["steve"])
        self.assertEqual(led["players"]["steve"]["days"], {"2026-12-24": 5})
        self.assertEqual(led["open"], {"steve": 1})
        self.assertEqual(led["days"], {"2026-12-24": {"up": 0, "sessions": 0}})


def summary(now, **over):
    s = {"v": 1, "at": int(now), "day": "2026-12-24", "online": ["Friend_1", "Stranger"],
         "players": [{"name": "Friend_1", "online": True, "last": int(now), "week": 3600, "total": 7200, "sessions": 3},
                     {"name": "Alex", "online": False, "last": int(now) - 86400, "week": 60, "total": 60, "sessions": 1}],
         "month_seconds": 36000, "spark": [0] * 13 + [4]}
    s.update(over)
    return s


class PageValidation(unittest.TestCase):
    def setUp(self):
        self.main = load_main()

    def test_agent_summary_passes_unchanged(self):
        a = load_agent()
        led = a.new_ledger()
        for i, name in enumerate(("Steve", "Alex", "Zed_3")):
            a.stats_event(led, name, "joined", T0 + i)
        a.stats_event(led, "Alex", "left", T0 + 50)
        s = a.stats_summary(led, T0 + 60)
        got = self.main.clean_stats(json.loads(json.dumps(s)))
        self.assertEqual(got, {k: v for k, v in s.items() if k != "v"})
        self.assertEqual(self.main.USER_RE.pattern, a.USER_RE.pattern)
        self.assertLessEqual(a.MAX_SUMMARY_PLAYERS, self.main.MAX_STAT_PLAYERS)
        self.assertEqual((a.MAX_ONLINE, a.SPARK_DAYS), (self.main.MAX_ONLINE, self.main.SPARK_DAYS))
        self.assertLess(a.MAX_SUMMARY_BYTES, self.main.MAX_GUEST_VALUE)

    def test_nothing_but_names_and_numbers_survives(self):
        c = self.main.clean_stats
        for bad in (None, [], "x", {"v": 2, "at": 5}, {"v": 1}, {"v": 1, "at": True}, {"v": 1, "at": "5"}):
            self.assertIsNone(c(bad))
        got = c({"v": 1, "at": 5, "day": "<img src=x>", "extra": "<script>", "month_seconds": 10**12,
                 "online": ["Steve", "steve", "<b>", "x y", 7, None, "Okay_1\n"],
                 "players": [{"name": "Steve", "online": "yes", "last": -1, "week": 10**9, "total": 1.5,
                              "sessions": True, "note": "<script>alert(1)</script>"},
                             {"name": "Steve"}, {"name": "<script>"}, {"name": "a b"}, "x", None],
                 "spark": [1, "2", -3, 10**9, None, 4]})
        self.assertEqual(got, {"at": 5, "day": None, "online": ["Steve"], "month_seconds": 0,
                               "players": [{"name": "Steve", "online": False, "last": 0, "week": 0, "total": 0,
                                            "sessions": 0}],
                               "spark": [0] * 8 + [1, 0, 0, 0, 0, 4]})
        self.assertNotIn("<", json.dumps(got))
        big = c({"v": 1, "at": 5, "online": [f"P_{i}" for i in range(500)],
                 "players": [{"name": f"P_{i}"} for i in range(500)], "spark": list(range(100))})
        self.assertEqual((len(big["online"]), len(big["players"]), len(big["spark"])),
                         (self.main.MAX_ONLINE, self.main.MAX_STAT_PLAYERS, 14))


class WhoSeesWhat(unittest.TestCase):
    def setUp(self):
        self.main = load_main()
        self.ping = {"online": 1, "max": 10, "version": "1.20.1"}
        self.main.ping_cached = lambda host, port: self.ping
        self.api = FakeCompute(self.main, status="RUNNING", stats=summary(time.time()))
        self.main._api = self.api

    def status(self, key, signed_in=True):
        """OWNER comes with a valid owner Google sign-in unless `signed_in` is False."""
        gtoken = id_token() if key is OWNER and signed_in else None
        out, code, _ = self.main.page(FakeRequest("GET", "/api/status", key, gtoken=gtoken))
        self.assertEqual(code, 200)
        return json.loads(out)

    def test_friend_gets_names_online_and_nothing_else(self):
        st = self.status(FRIEND)
        self.assertEqual(st["online_players"], ["Friend_1"])  # on the allowlist; "Stranger" is not
        self.assertNotIn("activity", st)
        text = json.dumps(st)
        for secret in ("Alex", "Stranger", "week", "sessions", "month_seconds", "spark", "7200"):
            self.assertNotIn(secret, text)

    def test_owner_gets_activity(self):
        a = self.status(OWNER)["activity"]
        self.assertTrue(a["live"])
        self.assertEqual([(p["name"], p["online"], p["week"], p["total"], p["sessions"]) for p in a["players"]],
                         [("Friend_1", True, 3600, 7200, 3), ("Alex", False, 60, 60, 1)])
        self.assertEqual((a["month_seconds"], a["spark"][-1], a["day"]), (36000, 4, "2026-12-24"))

    def test_no_report_yet(self):
        self.api.stats = None
        self.assertEqual(self.status(FRIEND)["online_players"], [])
        self.assertIsNone(self.status(OWNER)["activity"])

    def test_one_guest_read_serves_state_and_stats(self):
        for _ in range(5):
            self.status(FRIEND)
            self.status(OWNER)
        reads = [c for c in self.api.calls if c[1].startswith("/getGuestAttributes")]
        self.assertEqual(len(reads), 1)

    def test_nobody_shown_when_the_server_does_not_answer_or_is_empty(self):
        self.ping = None
        self.assertEqual(self.status(FRIEND)["online_players"], [])
        self.ping = {"online": 0, "max": 10, "version": "1.20.1"}
        self.assertEqual(self.status(FRIEND)["online_players"], [])

    def test_old_or_previous_boot_reports_are_not_live(self):
        for at in (time.time() - 3600,):
            self.api.stats = summary(at)
            self.assertEqual(self.status(FRIEND)["online_players"], [])
            a = self.status(OWNER)["activity"]
            self.assertFalse(a["live"])
            self.assertFalse(any(p["online"] for p in a["players"]))
        self.main._guest_cache[0] = 0
        self.api.stats = summary(time.time())
        self.api.inst["lastStartTimestamp"] = "2099-01-01T00:00:00+00:00"
        self.assertEqual(self.status(FRIEND)["online_players"], [])

    def test_last_report_is_kept_for_the_owner_after_the_vm_stops(self):
        self.status(OWNER)
        self.api.inst["status"] = "TERMINATED"
        self.api.stats = None
        a = self.status(OWNER)["activity"]
        self.assertFalse(a["live"])
        self.assertEqual(a["players"][0]["total"], 7200)
        self.assertFalse(any(p["online"] for p in a["players"]))
        st = self.status(FRIEND)
        self.assertEqual(st["online_players"], [])
        self.assertNotIn("Friend_1", json.dumps(st))

    def test_names_can_be_hidden_from_friends(self):
        self.main = load_main(SHOW_ONLINE_NAMES_TO_FRIENDS="false")
        os.environ.pop("SHOW_ONLINE_NAMES_TO_FRIENDS")
        self.main.ping_cached = lambda host, port: self.ping
        self.api.main, self.main._api = self.main, self.api
        st = self.status(FRIEND)
        self.assertEqual((st["online_players"], st["online"]), ([], 1))
        self.assertNotIn("Friend_1", json.dumps(st))
        self.assertEqual(self.status(OWNER)["online_players"], ["Friend_1"])
        # The owner, not signed in, is a friend here too.
        st = self.status(OWNER, signed_in=False)
        self.assertEqual((st["role"], st["online_players"]), ("friend", []))
        self.assertNotIn("activity", st)

    def test_owner_without_sign_in_gets_no_activity(self):
        st = self.status(OWNER, signed_in=False)
        self.assertEqual(st["role"], "friend")
        self.assertNotIn("activity", st)
        self.assertEqual(st, self.status(FRIEND))   # the very same answer: there is nothing to tell them apart

    def test_hostile_report_reaches_nobody(self):
        self.api.stats = "{\"v\":1,\"at\":" + str(int(time.time())) + ",\"online\":[\"<img onerror=x>\",\"Friend_1\"]," \
            "\"players\":[{\"name\":\"\\\"><script>\"}]}"
        st = self.status(OWNER)
        self.assertEqual(st["online_players"], ["Friend_1"])
        self.assertEqual(st["activity"]["players"], [])
        for junk in ("not json", "[" * 100000, "x" * 40000, "{\"v\":1}"):
            self.main._guest_cache[0] = 0
            self.main._stats_cache[0] = None
            self.api.stats = junk
            self.assertIsNone(self.status(OWNER)["activity"], junk[:20])


if __name__ == "__main__":
    unittest.main()
