"""The owner's read-only log viewer: what the agent publishes, what the page accepts, and who may read it."""

import json
import os
import tempfile
import time
import unittest

from helpers import FakeCompute, FakeRequest, id_token, load_agent, load_main

from helpers import FRIEND, OWNER  # the same key; OWNER is also signed in as the owner (helpers.Caller)
V = "[12:00:00] [Server thread/INFO]: "

DIRTY = [
    ("\x1b[31mred\x1b[0m \x1b]0;title\x07ok\x07\x00", "red ok"),
    ("a\tb\r", "a b"),
    ("Steve[/203.0.113.9:51234] logged in with entity id 5 at ([world]1.5, 64.0, -3.2)",
     "Steve[/[ip]] logged in with entity id 5 at ([world]1.5, 64.0, -3.2)"),
    ("/[2001:db8::1]:5555 lost connection", "/[ip] lost connection"),
    ("Disconnecting /2001:db8:0:0:0:0:0:1:5555: Timed out", "Disconnecting /[ip]: Timed out"),
    ("GameProfile[id=x,name=Steve] (/198.51.100.4:4000) lost connection", "GameProfile[id=x,name=Steve] (/[ip]) lost connection"),
    ("rcon from 10.1.2.3 and fe80::1 and ::1 and 2001:db8:1:2:3:4:5:6", "rcon from [ip] and [ip] and [ip] and [ip]"),
    ("mapped ::ffff:203.0.113.9 and [::ffff:198.51.100.4]:25565 and 64:ff9b::192.0.2.33 and 0:0:0:0:0:ffff:203.0.113.9 end",
     "mapped [ip] and [[ip]]:25565 and [ip] and [ip] end"),
    ("::ffff:cb00:7109 ::203.0.113.9 x", "[ip] [ip] x"),
    ("two hosts 203.0.113.9 198.51.100.4, 203.0.113.9,198.51.100.4", "two hosts [ip] [ip], [ip],[ip]"),
    (V + "Starting minecraft server version 1.20.1", V + "Starting minecraft server version 1.20.1"),
    ("at /data/libraries/net/minecraft/server/1.20.1/server-1.20.1.jar:12", "at /data/libraries/net/minecraft/server/1.20.1/server-1.20.1.jar:12"),
    ("abc\u202edcba\u2066x\u200b\ufeff", "abcdcbax"),
    ("<img src=x onerror=alert(1)>", "<img src=x onerror=alert(1)>"),  # plain text; the page uses textContent
    ("x" * 1000, "x" * 299 + "\u2026"),
]


class CleanText(unittest.TestCase):
    def test_agent_and_page_clean_identically(self):
        a, main = load_agent(), load_main()
        for name in ("ANSI_RE", "CTRL_RE", "IP_PEER_RE", "IP4_RE", "IP6_RE", "IP_RUN_RE"):
            self.assertEqual(getattr(a, name).pattern, getattr(main, name).pattern, name)
        self.assertEqual((a.MAX_LOG_TEXT, a.LOG_LEVELS), (main.MAX_LOG_TEXT, main.LOG_LEVELS))
        self.assertLess(a.MAX_LOG_DOC, main.MAX_GUEST_LOG)
        self.assertLessEqual(a.LOG_TAIL_LINES + a.AGENT_EVENT_LINES, main.MAX_LOG_ROWS)
        for dirty, clean in DIRTY:
            self.assertEqual(a.clean_text(dirty), clean, dirty[:40])
            self.assertEqual(main.clean_text(dirty), clean, dirty[:40])
            self.assertEqual(main.clean_text(clean), clean)

    def test_no_part_of_any_address_survives(self):
        main, a = load_main(), load_agent()
        octets = ("203", "113", "198", "51", "100")
        for text in ("::ffff:203.0.113.9", "[::ffff:203.0.113.9]", "/::ffff:203.0.113.9:51234", "::203.0.113.9",
                     "64:ff9b::203.0.113.9", "2001:db8::203.0.113.9", "0:0:0:0:0:ffff:203.0.113.9",
                     "Steve[/[::ffff:198.51.100.4]:51234] logged in", "from ::ffff:198.51.100.4.", "203.0.113.9:25565",
                     "x=203.0.113.9;y=198.51.100.4"):
            for fn in (main.clean_text, a.clean_text):
                out = fn(text)
                self.assertIn("[ip]", out, text)
                for o in octets:
                    self.assertNotIn(o, out, text)

    def test_no_control_characters_survive(self):
        main = load_main()
        out = main.clean_text("".join(chr(c) for c in list(range(0, 0x20)) + list(range(0x7f, 0xa0))) + "end")
        self.assertEqual(out, " end")  # the tab became a space


class AgentDoc(unittest.TestCase):
    def setUp(self):
        self.a = load_agent()
        self.tmp = tempfile.TemporaryDirectory()
        self.log = os.path.join(self.tmp.name, "latest.log")
        self.events = os.path.join(self.tmp.name, "events.log")

    def tearDown(self):
        self.tmp.cleanup()

    def doc(self):
        return self.a.log_doc(1798070400, self.log, self.events)

    def test_levels_tail_and_redaction(self):
        with open(self.log, "w") as f:
            f.write("".join(f"{V}line {i}\n" for i in range(700)))
            f.write("[12:00:01] [Server thread/WARN]: Can't keep up!\n")
            f.write("[12:00:02] [Server thread/ERROR]: Encountered an unexpected exception\n")
            f.write("java.lang.RuntimeException: boom\n\tat net.minecraft.Foo.bar(Foo.java:1)\n\n")
            f.write(V + "Steve[/203.0.113.9:51234] logged in with entity id 5\n")
            f.write(V + "<Steve> my chat says /ERROR] here\n")
            f.write("an unfinished li")
        with open(self.events, "w") as f:
            f.write("1798070400 rendered world.env for world (rev 3)\n1798070460 apply failed: boom\n"
                    "1798070470 refusing world 'x': its folder isn't a world\nnot-a-time junk\n")
        d = self.doc()
        mc = [r for r in d["lines"] if r[0] == "mc"]
        self.assertEqual(len(mc), self.a.LOG_TAIL_LINES - 1)  # the blank line is dropped
        self.assertEqual([r[1] for r in mc[-6:]], ["warn", "error", "error", "error", "info", "info"])
        self.assertEqual(mc[-3][2], " at net.minecraft.Foo.bar(Foo.java:1)")
        self.assertEqual(mc[-2][2], V + "Steve[/[ip]] logged in with entity id 5")
        self.assertNotIn("203.0.113.9", json.dumps(d))
        self.assertNotIn("unfinished", json.dumps(d))
        self.assertEqual([r[1:] for r in d["lines"] if r[0] == "agent"],
                         [["info", "[00:00:00] rendered world.env for world (rev 3)"],
                          ["error", "[00:01:00] apply failed: boom"],
                          ["warn", "[00:01:10] refusing world 'x': its folder isn't a world"]])

    def test_document_is_capped(self):
        with open(self.log, "w") as f:
            f.write("".join(V + "\u00e9" * 2000 + f" {i}\n" for i in range(3000)))
        d = self.doc()
        self.assertLessEqual(len(json.dumps(d, separators=(",", ":"))), self.a.MAX_LOG_DOC)
        self.assertTrue(all(len(r[2]) <= self.a.MAX_LOG_TEXT for r in d["lines"]))
        self.assertLessEqual(len(d["lines"]), self.a.LOG_TAIL_LINES)

    def test_symlinks_are_not_followed(self):
        secret = os.path.join(self.tmp.name, "secret")
        with open(secret, "w") as f:
            f.write("root:secret\n")
        os.symlink(secret, self.log)
        os.symlink(secret, self.events)
        self.assertEqual(self.doc()["lines"], [])
        real = os.path.join(self.tmp.name, "real")
        os.mkdir(real)
        with open(os.path.join(real, "latest.log"), "w") as f:
            f.write(V + "hello\n")
        os.symlink(real, os.path.join(self.tmp.name, "logs"))
        self.assertEqual(self.a.log_doc(1, os.path.join(self.tmp.name, "logs", "latest.log"), self.events)["lines"], [])

    def test_log_keeps_events_for_the_viewer(self):
        self.a.RUN_DIR = self.tmp.name
        self.a.log("switching one -> two\nsecond line")
        for _ in range(3000):
            self.a.log("x" * 100)
        self.assertLess(os.path.getsize(self.events), 70_000)
        d = self.doc()
        self.assertEqual(len(d["lines"]), self.a.AGENT_EVENT_LINES)
        with open(self.events) as f:
            self.assertTrue(all(line.split(" ", 1)[0].isdigit() for line in f))

    def test_publish_sends_one_capped_value_and_never_raises(self):
        sent = []

        class Resp:
            def read(self):
                return b""
        a = self.a
        a.SERVER_LOG, a.RUN_DIR = self.log, self.tmp.name
        with open(self.log, "w") as f:
            f.write(V + "hello\n")
        real = a.urllib.request.urlopen
        a.urllib.request.urlopen = lambda req, timeout=10: sent.append(req) or Resp()
        try:
            a.logs_step()
            a.logs_step()  # too soon: nothing sent
            # urlopen is patched for the whole process, so another test's leftover thread can show up
            # here (a backup report did): count only this channel's requests.
            sent = [r for r in sent if r.full_url.endswith("/guest-attributes/mclog/tail")]
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0].get_method(), "PUT")
            self.assertEqual(json.loads(sent[0].data)["lines"], [["mc", "info", V + "hello"]])
            a._logs["mono"] = None

            def boom(req, timeout=10):
                raise OSError("metadata down")
            a.urllib.request.urlopen = boom
            a.logs_step()
        finally:
            a.urllib.request.urlopen = real


def tail(now, lines=None):
    return {"v": 1, "at": int(now), "lines": lines if lines is not None else [
        ["mc", "info", V + "Done (3.2s)!"], ["mc", "warn", "Can't keep up!"], ["agent", "info", "[00:00:00] rendered"]]}


class PageValidation(unittest.TestCase):
    def setUp(self):
        self.main = load_main()

    def test_only_known_rows_and_clean_text(self):
        c = self.main.clean_logs
        for bad in (None, [], "x", {"v": 2, "at": 5}, {"v": 1}, {"v": 1, "at": "5"}):
            self.assertIsNone(c(bad))
        got = c({"v": 1, "at": 5, "extra": "x", "lines": [
            ["mc", "info", "ok \x1b[31mred\x1b[0m from 203.0.113.9\x07"], ["page", "info", "spoofed page line"],
            ["mc", "fatal", "x"], ["mc", "info"], ["mc", "info", 5], ["mc", "info", "x", "y"], "str", None,
            {"0": "mc"}, ["agent", "error", "y" * 5000], ["mc", "info", "  \x00 "]]})
        self.assertEqual(got, {"at": 5, "lines": [["mc", "info", "ok red from [ip]"],
                                                   ["agent", "error", "y" * 299 + "\u2026"]]})
        big = c({"v": 1, "at": 5, "lines": [["mc", "info", f"{i} " + "z" * 290] for i in range(5000)]})
        self.assertLessEqual(len(big["lines"]), self.main.MAX_LOG_ROWS)
        self.assertLessEqual(sum(len(r[2]) for r in big["lines"]), self.main.MAX_LOG_CHARS)
        self.assertTrue(big["lines"][0][2].startswith("4300 "))  # the newest rows are the ones kept

    def test_agent_document_passes_unchanged(self):
        a = load_agent()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        log = os.path.join(tmp.name, "latest.log")
        with open(log, "w") as f:
            f.write(V + "Steve[/203.0.113.9:51234] logged in\n[12:00:01] [Server thread/WARN]: slow \x1b[1m!\n")
        d = a.log_doc(5, log, os.path.join(tmp.name, "none"))
        self.assertEqual(self.main.clean_logs(json.loads(json.dumps(d))), {"at": 5, "lines": d["lines"]})


class Endpoint(unittest.TestCase):
    def setUp(self):
        self.main = load_main()
        self.main.ping_cached = lambda host, port: None
        self.api = FakeCompute(self.main, status="RUNNING", logs=tail(time.time()))
        self.main._api = self.api

    def get(self, path, key, signed_in=True):
        """OWNER comes with a valid owner Google sign-in unless `signed_in` is False."""
        gtoken = id_token() if key is OWNER and signed_in else None
        out, code, _ = self.main.page(FakeRequest("GET", path, key, gtoken=gtoken))
        return code, json.loads(out)

    def reads(self):
        return [c[1] for c in self.api.calls if c[1].startswith("/getGuestAttributes")]

    def test_owner_only(self):
        code, body = self.get("/api/logs", FRIEND)
        self.assertEqual(code, 403)
        self.assertNotIn("lines", body)
        # (the key alone is a friend whoever holds it: that is the FRIEND case above)
        out, code, _ = self.main.page(FakeRequest("GET", "/api/logs", OWNER, gtoken=id_token(sig="bad")))
        self.assertEqual((code, "lines" in json.loads(out)), (403, False))
        out, code, _ = self.main.page(FakeRequest("GET", "/api/logs", FRIEND, gtoken=id_token(email="someone@example.com")))
        self.assertEqual(code, 403)  # a real Google account that is nobody here
        out, code, _ = self.main.page(FakeRequest("GET", "/api/logs", "owner-token", gtoken=id_token()))
        self.assertEqual(code, 404)  # the retired owner key opens nothing, signed in or not
        self.assertEqual(self.get("/api/logs", None)[0], 404)
        self.assertEqual(self.get("/api/logs", "wrong")[0], 404)
        self.assertEqual(self.reads(), [])
        out, code, _ = self.main.page(FakeRequest("POST", "/api/logs", OWNER, body={"cmd": "op Steve"}, gtoken=id_token()))
        self.assertEqual(code, 404)  # there is nothing to send to
        self.get("/api/status", FRIEND)
        self.assertNotIn("Done (3.2s)", json.dumps(self.get("/api/status", FRIEND)[1]))

    def test_owner_reads_the_tail(self):
        code, body = self.get("/api/logs", OWNER)
        self.assertEqual(code, 200)
        self.assertTrue(body["live"] and body["running"])
        self.assertEqual([r[0] for r in body["lines"]], ["mc", "mc", "agent"])
        self.assertEqual(body["lines"][1], ["mc", "warn", "Can't keep up!"])

    def test_guest_reads_stay_at_one_per_window(self):
        self.get("/api/status", FRIEND)                # a status poll just used this window's read
        code, body = self.get("/api/logs", OWNER)
        self.assertEqual((code, body["lines"], body["at"]), (200, [], None))  # nothing yet; no extra read
        for _ in range(5):
            self.get("/api/status", FRIEND)
            self.get("/api/logs", OWNER)
        self.assertEqual(self.reads(), ["/getGuestAttributes?queryPath=mc%2F"])
        self.main._guest_cache[0] = 0                  # the next window: one read brings state, stats and logs
        self.get("/api/status", FRIEND)
        self.assertEqual(self.reads()[1:], ["/getGuestAttributes?queryPath="])
        self.assertEqual(len(self.get("/api/logs", OWNER)[1]["lines"]), 3)
        self.main._guest_cache[0] = 0
        self.main._logs_cache[0] -= 120                # the owner closed the viewer a while ago
        self.get("/api/status", FRIEND)
        self.assertEqual(self.reads()[2:], ["/getGuestAttributes?queryPath=mc%2F"])

    def test_last_tail_is_kept_after_the_vm_stops(self):
        self.get("/api/logs", OWNER)
        self.api.inst["status"] = "TERMINATED"
        n = len(self.reads())
        code, body = self.get("/api/logs", OWNER)
        self.assertEqual((code, body["live"], body["running"], len(body["lines"])), (200, False, False, 3))
        self.assertEqual(len(self.reads()), n)

    def test_hostile_values_show_nothing(self):
        for junk in ("not json", "[" * 100000, "x" * 300000, "{\"v\":1}",
                     json.dumps(tail(time.time(), [["mc", "info", "z" * 290]] * 2000))[:262145]):
            self.main._guest_cache[0] = 0
            self.main._logs_cache[1] = None
            self.api.logs = junk
            code, body = self.get("/api/logs", OWNER)
            self.assertEqual((code, body["lines"]), (200, []), junk[:20])
        self.main._guest_cache[0] = 0
        self.api.logs = tail(time.time(), [["mc", "info", "<script>alert(1)</script>\x1b[2J\x07 from 203.0.113.9"]])
        body = self.get("/api/logs", OWNER)[1]
        self.assertEqual(body["lines"], [["mc", "info", "<script>alert(1)</script> from [ip]"]])

    def test_adding_a_player_while_mojang_is_down_still_works(self):
        # The log helper must not be shadowed by a local variable (it once was, as note()).
        def down(*a, **k):
            raise self.main.requests.RequestException("mojang unreachable")
        self.main.requests.get = down
        out, code, _ = self.main.page(FakeRequest("POST", "/api/players", OWNER, gtoken=id_token(),
                                                  body={"action": "add", "name": "NewFriend", "verify": True}))
        self.assertEqual(code, 200, out)
        self.assertIn("Couldn't reach Mojang", json.loads(out)["message"])
        self.assertIn("NewFriend", [p["name"] for p in self.api.config()["players"]])
        page = [r for r in self.get("/api/logs", OWNER)[1]["lines"] if r[0] == "page"]
        self.assertEqual((page[-1][1], page[-1][2].split("] ", 1)[1]), ("warn", "mojang lookup: mojang unreachable"))

    def test_no_local_variable_hides_the_log_helper(self):
        import ast
        with open(self.main.__file__) as f:
            tree = ast.parse(f.read())
        for fn in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
            names = {t.id for n in ast.walk(fn) if isinstance(n, (ast.Assign, ast.AugAssign, ast.AnnAssign))
                     for tgt in (n.targets if isinstance(n, ast.Assign) else [n.target])
                     for t in ast.walk(tgt) if isinstance(t, ast.Name)} | {a.arg for a in fn.args.args}
            self.assertFalse(names & {"log_event", "clean_text", "guest_state"}, fn.name)

    def test_page_problems_are_listed_and_cleaned(self):
        def broken(method, url, timeout=15, **kw):
            raise self.main.ComputeError("POST start: HTTP 500: backend 203.0.113.9 said \x1b[31mno\x07")
        self.main._api = broken
        self.assertEqual(self.get("/api/status", OWNER)[0], 502)
        self.main._api = self.api
        for _ in range(100):
            self.main.log_event("warn", "again")
        self.main.log_event("bogus-level", "last")
        body = self.get("/api/logs", OWNER)[1]
        page = [r for r in body["lines"] if r[0] == "page"]
        self.assertEqual(len(page), self.main.PAGE_EVENTS)
        self.assertEqual(page[-1][1], "error")
        self.main._events.clear()
        self.main._api = broken
        self.get("/api/status", OWNER)
        self.main._api = self.api
        row = [r for r in self.get("/api/logs", OWNER)[1]["lines"] if r[0] == "page"][0]
        self.assertRegex(row[2], r"^\[\d\d:\d\d:\d\d\] compute error: POST start: HTTP 500: backend \[ip\] said no$")


if __name__ == "__main__":
    unittest.main()
