"""Start-up progress: the agent's milestones (mc/boot), what the page passes on, and the browser's maths."""
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest

from helpers import ROOT, FakeCompute, FakeRequest, load_agent, load_main

STATIC = os.path.join(ROOT, "functions", "static")
HEAD = "[24Dec2026 01:00:00.000] [Server thread/INFO] [net.minecraft.server.dedicated.DedicatedServer/]: "
WORKER = "[01:00:00] [Worker-Main-1/INFO]: "


class Agent(unittest.TestCase):
    def setUp(self):
        self.a = load_agent()
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        os.makedirs(os.path.join(d, "data", "logs"))
        self.a.RUN_DIR, self.a.DATA = d, os.path.join(d, "data")
        self.a.BOOT_FILE, self.a.BOOTS, self.a.APPLIED = (os.path.join(d, n) for n in ("boot.json", "boots.json", "applied.json"))
        self.a.SERVER_LOG = self.log = os.path.join(d, "data", "logs", "latest.log")
        self.sent = []
        self.timeouts = []
        self.a.put_guest = lambda key, value, timeout=10: (self.timeouts.append(timeout), self.sent.append((key, json.loads(json.dumps(value))))) and True
        self.a.uptime = lambda: 30.0
        self.a.log = lambda msg: None

    def tearDown(self):
        self.tmp.cleanup()

    def write_log(self, *lines, mode="a"):
        with open(self.log, mode) as f:
            f.write("".join(line + "\n" for line in lines))

    def test_mark_takes_only_fixed_codes(self):
        with self.assertRaises(SystemExit):
            self.a.do_mark("done")          # a log milestone, not one the startup script may set
        with self.assertRaises(SystemExit):
            self.a.do_mark("disk; reboot")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.a.MARK_STAGES, ("script", "disk", "install", "docker", "settings", "pull", "pulled", "up"))

    def test_marks_report_the_stage_and_seconds_since_boot(self):
        self.a.do_mark("script")
        self.a.uptime = lambda: 99.0        # only the first mark fixes when the boot began
        self.a.do_mark("disk")
        key, doc = self.sent[-1]
        self.assertEqual(key, "boot")
        self.assertEqual((doc["stage"], doc["kind"], doc["typ"], doc["n"]), ("disk", "load", {}, 0))
        self.assertEqual(set(doc["t"]), {"script", "disk"})
        self.assertTrue(29 <= doc["t"]["script"] <= 31, doc)
        self.assertEqual(set(doc), {"v", "at", "start", "stage", "pct", "t", "kind", "typ", "n"})
        self.assertEqual(self.timeouts, [3, 3])     # a stalled metadata server can't hold the boot up for long

    def test_settings_mark_learns_the_world_and_whether_it_is_new(self):
        with open(self.a.APPLIED, "w") as f:
            json.dump({"rev": 3, "world": "fresh", "players": []}, f)
        self.a.do_mark("settings")
        self.assertEqual(self.sent[-1][1]["kind"], "gen")           # no level.dat yet
        os.makedirs(os.path.join(self.a.DATA, "fresh"))
        open(os.path.join(self.a.DATA, "fresh", "level.dat"), "w").close()
        os.remove(self.a.BOOT_FILE)
        self.a.do_mark("settings")
        self.assertEqual(self.sent[-1][1]["kind"], "load")
        self.assertEqual(self.a.load_boot()["world"], "fresh")

    def test_a_mark_never_fails_the_boot(self):
        def boom(*a, **k):
            raise OSError("metadata down")
        self.a.put_guest = boom
        self.a.do_mark("disk")              # no exception

    def test_scan_reads_milestones_and_the_spawn_percentage(self):
        self.write_log("[init] Running as uid=1000",
                       "[01:00:00] [main/INFO] [cpw.mods.modlauncher.Launcher/MODLAUNCHER]: ModLauncher running: args [--x]")
        self.assertEqual(self.a.boot_scan(self.log, 0), ({"java", "mods"}, None))
        self.write_log(HEAD + "Starting minecraft server version 1.20.1", HEAD + 'Preparing level "world"',
                       HEAD + "Preparing start region for dimension minecraft:overworld",
                       WORKER + "Preparing spawn area: 0%", WORKER + "Preparing spawn area: 47%", WORKER + "Preparing spawn area: 31%")
        self.assertEqual(self.a.boot_scan(self.log, 0), ({"java", "mods", "server", "level", "spawn"}, 47))
        self.write_log("[01:00:09 INFO]: Done (9.812s)! For help, type \"help\"")     # Paper's head
        seen, pct = self.a.boot_scan(self.log, 0)
        self.assertEqual((("done" in seen), pct), (True, 100))

    def test_scan_ignores_the_previous_runs_log_and_chat(self):
        self.write_log(HEAD + 'Done (3.1s)! For help, type "help"')
        self.assertEqual(self.a.boot_scan(self.log, time.time() + 60), (set(), None))   # written before this start
        # Chat and commands can't fake a milestone: the message must follow the head directly.
        self.write_log(HEAD + '<Griefer> Done (1.0s)! For help, type "help"',
                       HEAD + "[Not Secure] <Griefer> Preparing spawn area: 99%",
                       HEAD + "[Griefer: Preparing spawn area: 99%]",
                       HEAD + "Griefer issued server command: /say ]: Done (1s)! For help, type \"help\"",
                       "Preparing spawn area: 88%", WORKER + "Preparing spawn area: 1234%", mode="w")
        self.assertEqual(self.a.boot_scan(self.log, 0), ({"java"}, None))
        os.remove(self.log)
        os.symlink("/etc/hostname", self.log)
        self.assertEqual(self.a.boot_scan(self.log, 0), (set(), None))

    def run_start(self, world="world", kind="load", took=(5, 20, 40)):
        """One whole start through boot_step: java, then server, then done, at the given seconds."""
        now, real = [1000.0], time.time
        self.a.time.time = lambda: now[0]       # the time module is shared: put it back afterwards
        self.addCleanup(setattr, time, "time", real)
        b = self.a.new_boot(1000.0, world=world, kind=kind)
        b["t"]["up"] = 0
        self.a._boot.update(b=b, mono=None)
        steps = (("[init] hello",), (HEAD + "Starting minecraft server version 1.20.1",), (HEAD + 'Done (1.0s)! For help, type "help"',))
        open(self.log, "w").close()
        os.utime(self.log, (2000, 2000))
        out = []
        for secs, lines in zip(took, steps):
            now[0] = 1000.0 + secs
            self.write_log(*lines)
            os.utime(self.log, (2000, 2000))
            self.a._boot["mono"] = None
            out.append(self.a.boot_step({"world": world}))
        return out

    def test_step_follows_the_log_then_remembers_how_long_it_took(self):
        self.assertEqual(self.run_start(), [True, True, False])     # quick looks stop once it is done
        doc = self.sent[-1][1]
        self.assertEqual((doc["stage"], doc["pct"], doc["t"]), ("done", None, {"up": 0, "java": 5, "server": 20, "done": 40}))
        boots = self.a.load_boots()
        self.assertEqual(boots["worlds"]["world"]["load"], [{"up": 0, "java": 5, "server": 15, "done": 20}])
        n = len(self.sent)
        self.a._boot["mono"] = None
        self.assertFalse(self.a.boot_step({"world": "world"}))      # nothing more to do or send
        self.assertEqual(len(self.sent), n)

    def test_typical_is_the_median_of_the_last_five_starts_of_that_world(self):
        for done in (40, 50, 300, 44, 46, 48, 42):
            self.run_start(took=(5, 20, done))
        boots = self.a.load_boots()
        self.assertEqual(len(boots["worlds"]["world"]["load"]), 5)
        b = self.a.new_boot(0, world="world")
        typ, n = self.a.boot_typical(b, boots)
        self.assertEqual((typ["done"], typ["java"], n), (26, 5, 5))  # median of 280, 24, 26, 28, 22
        # A world never started before borrows other worlds' loading times; a new world has no estimate.
        self.assertEqual(self.a.boot_typical(self.a.new_boot(0, world="other"), boots), (typ, 0))
        self.assertEqual(self.a.boot_typical(self.a.new_boot(0, world="other", kind="gen"), boots), ({}, 0))

    def test_a_start_not_watched_from_the_beginning_is_not_remembered(self):
        b = self.a.new_boot(0, world="world")
        b["t"] = {"up": 90000 - 5, "done": 90000 - 1}     # the agent came back a day into the session
        self.a.record_boot(b)
        self.assertEqual(self.a.load_boots()["worlds"], {})

    def test_record_file_is_cleaned_when_read(self):
        with open(self.a.BOOTS, "w") as f:
            json.dump({"last": "../x", "worlds": {"../x": {"load": [{"done": 5}]}, "world": {
                "load": [{"done": 7, "evil": 1, "java": -3, "up": "9"}, "junk", {}], "gen": "no"}}}, f)
        self.assertEqual(self.a.load_boots(), {"v": 1, "last": None, "worlds": {"world": {"load": [{"done": 7}], "gen": []}}})
        with open(self.a.BOOTS, "w") as f:
            f.write("{not json")
        self.assertEqual(self.a.load_boots()["worlds"], {})

    def test_step_never_raises(self):
        def boom(*a, **k):
            raise RuntimeError("x")
        self.a._boot.update(b=None, mono=None)
        self.a.boot_scan = boom
        self.assertFalse(self.a.boot_step({"world": "world"}))

    def test_world_switch_starts_a_new_count(self):
        self.a.boot_restart("second", "gen", 1234.0)
        doc = self.sent[-1][1]
        self.assertEqual((doc["stage"], doc["t"], doc["kind"]), ("up", {"up": 0}, "gen"))
        self.assertEqual((self.a._boot["b"]["world"], self.a._boot["b"]["since"]), ("second", 1234.0))

    def test_startup_script_marks_every_milestone_and_cannot_fail_on_one(self):
        with open(os.path.join(ROOT, "scripts", "startup.sh.tftpl")) as f:
            sh = f.read()
        self.assertIn('mark() { /usr/bin/python3 -I /usr/local/sbin/mc-agent mark "$1" || true; }', sh)
        marks = [line.split()[1] for line in sh.splitlines() if line.strip().startswith("mark ") and len(line.split()) == 2]
        self.assertEqual(marks, list(self.a.MARK_STAGES[:2]) + ["install", "docker", "settings", "pull", "pulled", "up"])
        self.assertLess(sh.index("MC_AGENT_SCRIPT\nchmod"), sh.index("mark script"))   # the agent is installed first


class Page(unittest.TestCase):
    def setUp(self):
        self.m = load_main()

    def doc(self, **kw):
        now = int(time.time())
        d = {"v": 1, "at": now, "start": now - 60, "stage": "spawn", "pct": 43, "kind": "load", "n": 3,
             "t": {"script": 20, "up": 30, "spawn": 55}, "typ": {"script": 21, "done": 25}}
        d.update(kw)
        return d

    def test_clean_keeps_only_fixed_codes_and_numbers(self):
        c = self.m.clean_boot(self.doc(t={"script": 20, "evil": 1, "disk": "4", "up": -1, "java": 10 ** 9, "done": True},
                                       typ={"done": 25, "<b>": 1}, pct=143, kind="<script>", n="many", extra="x"))
        self.assertEqual((c["t"], c["typ"], c["pct"], c["kind"], c["n"]), ({"script": 20}, {"done": 25}, None, "load", 0))
        self.assertEqual(set(c), {"at", "start", "stage", "pct", "t", "typ", "kind", "n"})
        for bad in (None, [], "x", self.doc(stage="hacked"), self.doc(stage=None), self.doc(at="now"), self.doc(start=None),
                    self.doc(start=int(time.time()) + 999)):
            self.assertIsNone(self.m.clean_boot(bad))
        self.assertEqual(self.m.BOOT_STAGES, load_agent().BOOT_STAGES)

    def status(self, api, key="friend-token"):
        self.m._api = api
        self.m.ping_cached = lambda h, p: None
        body, code, _ = self.m.page(FakeRequest("GET", "/api/status", key))
        self.assertEqual(code, 200)
        return json.loads(body)

    def test_friends_get_progress_of_this_start_only(self):
        api = FakeCompute(self.m, status="RUNNING", boot=self.doc())
        api.inst["lastStartTimestamp"] = "2026-12-24T00:00:00+00:00"
        key = "friend-token"
        st = self.status(api, key)
        self.assertEqual(st["role"], "friend")
        b = st["boot"]
        self.assertEqual((b["stage"], b["pct"], b["kind"], b["n"]), ("spawn", 43, "load", 3))
        self.assertTrue(59 <= b["elapsed"] <= 62)
        self.assertEqual(set(b), {"stage", "pct", "t", "typ", "kind", "n", "elapsed"})

    def test_no_progress_from_an_earlier_boot_or_a_stopped_vm(self):
        key = "friend-token"
        old = self.doc()
        api = FakeCompute(self.m, status="RUNNING", boot=old)
        api.inst["lastStartTimestamp"] = "2099-01-01T00:00:00+00:00"   # the VM started after that report
        self.assertIsNone(self.status(api, key)["boot"])
        self.m = load_main()
        self.assertIsNone(self.status(FakeCompute(self.m, status="TERMINATED", boot=self.doc()), key)["boot"])
        self.m = load_main()
        self.assertIsNone(self.status(FakeCompute(self.m, status="RUNNING", boot={"stage": "nope"}), key)["boot"])


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class Browser(unittest.TestCase):
    def run_js(self, body):
        script = """
const vm = require("vm"), fs = require("fs");
const ctx = {}; vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
const R = (src) => vm.runInContext(src, ctx);
const bootView = R("bootView"), bootLine = R("bootLine"), fmtLeft = R("fmtLeft"), fmtClock = R("fmtClock");
""" + body
        out = subprocess.run(["node", "-e", script, os.path.join(STATIC, "progress.js")], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    TYP = {"script": 20, "disk": 4, "docker": 3, "settings": 1, "pull": 0, "pulled": 5, "up": 3,
           "java": 14, "mods": 10, "server": 35, "level": 4, "spawn": 5, "done": 22}

    def test_a_whole_start_never_moves_the_bar_backwards(self):
        got = self.run_js("""
const typ = %s, order = R("BOOT_ORDER"), fracs = [], states = [];
let t = {}, at = 0;
const push = (boot, running, ready, sincePoll) => { const v = bootView({ boot, typ, running, ready, sinceClick: at, sincePoll, from: "wake" });
  fracs.push(v.frac); states.push(v.now ? v.now.id : "end"); return v; };
for (at = 0; at < 20; at += 4) push(null, false, false, 0);                       // machine waking
at = 0;
for (const m of order) { if (m === "install") continue; at += typ[m] + 3; t = { ...t, [m]: at };   // each milestone, 3 s late
  const boot = { stage: m, pct: m === "spawn" ? 0 : null, t, typ, kind: "load", n: 2, elapsed: at };
  push(boot, true, false, 0); push(boot, true, false, 2); }
for (const pct of [10, 60, 99]) push({ stage: "spawn", pct, t: Object.fromEntries(Object.entries(t).filter(([k]) => k !== "done")), typ, kind: "load", n: 2, elapsed: at }, true, false, 0);
const end = push({ stage: "done", pct: 100, t, typ, kind: "load", n: 2, elapsed: at + 4 }, true, true, 0);
console.log(JSON.stringify({ fracs, states, endTasks: end.tasks.map((k) => k.state), secs: end.tasks.map((k) => k.secs) }));
""" % json.dumps(self.TYP))
        f = got["fracs"]
        # The spawn-percentage samples at the end replay an earlier moment; before them it only grows.
        grow = f[:-4]
        self.assertTrue(all(b >= a - 1e-9 for a, b in zip(grow, grow[1:])), grow)
        self.assertTrue(all(0 <= x <= 1 for x in f))
        self.assertEqual(f[-1], 1)
        self.assertEqual(got["states"][0], "wake")
        self.assertEqual(set(got["endTasks"]), {"done"})
        self.assertEqual(got["secs"][1], self.TYP["script"] + 3)     # "Boot the system": kernel to startup script

    def test_estimate_text(self):
        got = self.run_js("""
const typ = %s;
const mid = { stage: "server", pct: null, t: { script: 20, up: 36, java: 50, mods: 60, server: 95 }, typ, kind: "load", n: 3, elapsed: 97 };
const v = bootView({ boot: mid, running: true, ready: false, sinceClick: 120, sincePoll: 1, from: "wake" });
const late = bootView({ boot: { ...mid, elapsed: 400 }, running: true, ready: false, sinceClick: 420, sincePoll: 0, from: "wake" });
const guess = bootView({ boot: null, typ: null, running: false, ready: false, sinceClick: 3, sincePoll: 0, from: "wake" });
const sw = bootView({ boot: { stage: "up", pct: null, t: { up: 0 }, typ: {}, kind: "gen", n: 0, elapsed: 2 }, running: true, ready: false, sinceClick: 2, sincePoll: 0, from: "files", gen: true });
const spawn = bootView({ boot: { ...mid, stage: "spawn", pct: 50, t: { ...mid.t, level: 99, spawn: 104 }, elapsed: 110 }, running: true, ready: false, sinceClick: 130, sincePoll: 0, from: "wake" });
console.log(JSON.stringify({ now: v.now.id, left: Math.round(v.left), line: bootLine(v, 125), late: bootLine(late, 430), guess: bootLine(guess, 3),
  sw: sw.tasks.map((k) => k.label), swNow: sw.now.id, spawn: bootLine(spawn, 130), spawnLeft: Math.round(spawn.left),
  fmt: [0, 7, 12, 59, 61, 80, 125, 3600].map(fmtLeft), secs: [0, 7, 59, 60, 65, 3725].map(fmtClock) }));
""" % json.dumps(self.TYP))
        self.assertEqual((got["now"], got["left"]), ("world", 4 + 5 - 3 + 22 + 5))
        self.assertEqual(got["line"], "Loading the world \u00b7 2:05 so far \u00b7 about 30 s left")
        self.assertIn("taking a little longer than usual", got["late"])
        self.assertTrue(got["guess"].endswith("left (rough guess)"), got["guess"])
        self.assertEqual(got["sw"], ["Setting up the server files", "Starting Java", "Generating the world", "Preparing spawn area", "Opening to players"])
        self.assertEqual(got["swNow"], "files")
        self.assertEqual((got["spawn"], got["spawnLeft"]), ("Preparing spawn area 50% \u00b7 2:10 so far \u00b7 about 20 s left", 16))
        self.assertEqual(got["fmt"], ["a few seconds", "a few seconds", "about 10 s", "about 1 min", "about 1 min", "about 1 min 20 s",
                                      "about 2 min 10 s", "about 60 min"])
        self.assertEqual(got["secs"], ["0:00", "0:07", "0:59", "1:00", "1:05", "62:05"])

    def test_wired_into_the_page_without_touching_the_bars_look(self):
        def read(name):
            with open(os.path.join(STATIC, name)) as f:
                return f.read()
        html, js, css, prog = read("index.html"), read("app.js"), read("app.css"), read("progress.js")
        self.assertLess(html.index("/static/progress.js"), html.index("/static/app.js"))
        self.assertIn('<div class="load-detail hide" id="loadDetail" aria-live="off">', html)   # not read out every second
        self.assertIn('<div class="pbar" role="progressbar" aria-valuemin="0" aria-valuemax="100" id="pbar"><i id="pfill"></i></div>', html)
        self.assertIn("seq.pct = Math.round(Math.max(seq.pct || 0, pct))", js)                   # never backwards
        self.assertIn(".pbar { height: 18px; background: #000; box-shadow: inset 0 0 0 2px #8a8a8a; padding: 4px; }", css)
        self.assertIn("transition: width .6s steps(12)", css)
        fn = js[js.index("function paintDetail("):js.index("function paintSeq()")]
        # One status line under the bar, no step list; its height is reserved, so the bar doesn't move.
        self.assertIn(".load-detail p { margin: 0; min-height: 3em; }", css)
        detail = html[html.index('id="loadDetail"'):html.index("</div>", html.index('id="loadDetail"'))]
        self.assertEqual((detail.count("<p"), detail.count("<ol"), detail.count("<li")), (1, 0, 0))
        for gone in ("loadSteps", "createElement"):
            self.assertNotIn(gone, fn)
        self.assertNotIn(".load-detail li", css)
        self.assertIn('<div class="load-addr ghost" id="loadAddr">', html)        # space kept from the start
        self.assertIn(".load-addr.ghost { visibility: hidden; }", css)
        self.assertIn('setCls($("loadAddr"), "ghost", !showAddr)', js)
        # With a fixed name configured, the "or + IP" row's space is kept too, before the name works.
        self.assertIn('const rowLoading = row || !!(st && st.fixed_name_set);', js)
        self.assertIn('const want = p.closest("#loadAddr") ? rowLoading : row;', js)
        self.assertIn(".ipfb.empty { visibility: hidden; }", css)
        self.assertIn(".load-addr.named > p:first-child { min-height: 3em; }", css)
        self.assertIn('setCls($("loadAddr"), "named", !!(st && (st.fixed_name_set || st.fixed_name)))', js)
        self.assertEqual(js.count('localStorage.setItem("mc-boot-usual"'), 1)
        self.assertIn("usual !== seq.usualSaved", js)
        for banned in ("innerHTML", "document.", "window.", "fetch(", "localStorage"):
            self.assertNotIn(banned, prog)                                                       # pure functions
        self.assertNotIn("innerHTML", fn)
        _, code, h = load_main().page(FakeRequest("GET", "/static/progress.js"))
        self.assertEqual((code, h["Content-Type"]), (200, "text/javascript; charset=utf-8"))


if __name__ == "__main__":
    unittest.main()
