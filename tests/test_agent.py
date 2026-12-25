import os
import tempfile
import unittest

from helpers import load_agent


class AgentFiles(unittest.TestCase):
    def setUp(self):
        self.a = load_agent()
        self.tmp = tempfile.TemporaryDirectory()
        self.data = self.tmp.name
        self.a.DATA = self.data

    def tearDown(self):
        self.tmp.cleanup()

    def world(self, name, level=True):
        os.makedirs(os.path.join(self.data, name))
        if level:
            open(os.path.join(self.data, name, "level.dat"), "w").close()

    def test_render_env(self):
        env = self.a.render_env("w2", {"seed": "-42", "mode": "creative", "difficulty": "easy",
                                       "level_type": "large_biomes", "hardcore": False, "created": 0},
                                [{"name": "Abc", "op": True}, {"name": "Def", "op": False}])
        self.assertIn("LEVEL=w2\n", env)
        self.assertIn("LEVEL_TYPE=minecraft:large_biomes\n", env)
        self.assertIn("WHITELIST=Abc,Def\n", env)
        self.assertIn("OPS=Abc\n", env)
        self.assertIn("SEED=-42\n", env)
        hard = self.a.render_env("w", {"seed": "", "mode": "survival", "difficulty": "easy",
                                       "level_type": "normal", "hardcore": True, "created": 0}, [])
        self.assertIn("DIFFICULTY=hard\n", hard)
        self.assertNotIn("SEED", hard)

    def test_delete_world_and_dimensions(self):
        self.world("old")
        self.world("old_nether", level=False)
        self.world("keep")
        self.assertTrue(self.a.delete_world("old", {"keep"}, self.data))
        self.assertEqual(sorted(os.listdir(self.data)), ["keep"])

    def test_delete_refuses(self):
        self.world("cur")
        self.world("notaworld", level=False)
        self.world("target")
        os.symlink(os.path.join(self.data, "target"), os.path.join(self.data, "link"))
        self.assertFalse(self.a.delete_world("cur", {"cur"}, self.data))
        self.assertFalse(self.a.delete_world("notaworld", set(), self.data))
        self.assertFalse(self.a.delete_world("link", set(), self.data))
        self.assertFalse(self.a.delete_world("mods", set(), self.data))
        self.assertFalse(self.a.delete_world("../x", set(), self.data))
        self.assertTrue(os.path.isdir(os.path.join(self.data, "target")))
        self.assertTrue(self.a.delete_world("gone-already", set(), self.data))

    def test_usable_target(self):
        self.world("real")
        self.world("half", level=False)
        open(os.path.join(self.data, "half", self.a.MARKER), "w").close()
        self.assertTrue(self.a.usable_target("real", self.data))
        self.assertTrue(self.a.usable_target("brand-new", self.data))
        self.assertTrue(self.a.usable_target("half", self.data))       # agent-made, first start interrupted
        self.world("journeymap", level=False)
        self.assertFalse(self.a.usable_target("journeymap", self.data))  # a mod's folder: never a world
        self.assertFalse(self.a.usable_target("config", self.data))
        self.assertEqual(self.a.scan_others(self.data), ["journeymap"])

    def test_mod_folder_never_becomes_a_world_or_gets_deleted(self):
        self.world("cur")
        self.world("schematics", level=False)
        open(os.path.join(self.data, "schematics", "build.nbt"), "w").close()
        cfg = {"world": "schematics", "worlds": {"schematics": {}, "cur": {}}}
        self.assertEqual(self.a.choose_world(cfg, "cur"), "cur")      # refused, stays on the old world
        self.assertFalse(self.a.delete_world("schematics", {"cur"}, self.data))
        self.assertTrue(os.path.exists(os.path.join(self.data, "schematics", "build.nbt")))

    def test_prepare_world_dir_marks_new_worlds(self):
        self.a.prepare_world_dir("fresh", self.data)
        self.assertTrue(os.path.isfile(os.path.join(self.data, "fresh", self.a.MARKER)))
        self.assertTrue(self.a.usable_target("fresh", self.data))
        self.assertTrue(self.a.delete_world("fresh", set(), self.data))  # never-started agent world can go
        self.assertFalse(os.path.exists(os.path.join(self.data, "fresh")))

    def test_trailing_newline_rejected(self):
        for name in ("world\n", "abc\n"):
            self.assertFalse(self.a.valid_world_name(name))
        self.assertEqual(self.a.clean_players([{"name": "bob\n"}, {"name": "Bob_1"}]), [{"name": "Bob_1", "op": False}])
        self.assertIsNone(self.a.clean_world({"seed": "123\n"}))

    def test_scan_worlds(self):
        self.world("aa")
        self.world("logs")
        self.world("bb", level=False)
        self.assertEqual([w["name"] for w in self.a.scan_worlds(self.data)], ["aa"])


class AgentCommands(unittest.TestCase):
    def setUp(self):
        self.a = load_agent()
        self.cmds = []

        class R:
            returncode, stdout, stderr = 0, "", ""

        def fake_run(args, timeout=120):
            self.cmds.append(args)
            r = R()
            if args[:3] == ["docker", "inspect", "-f"]:
                r.stdout = "running\n"
            if "mc-monitor" in args:
                r.stdout = "localhost:25565 : version=1.20.1 online=2 max=20 motd='x'"
            return r
        self.a.run = fake_run
        self.a.time.sleep = lambda s: None
        self.a.report = lambda *a, **k: None
        self.tmp = tempfile.TemporaryDirectory()
        self.a.WORLD_ENV = os.path.join(self.tmp.name, "world.env")
        self.a.BUSY = os.path.join(self.tmp.name, "busy")
        self.a.APPLIED = os.path.join(self.tmp.name, "applied.json")
        self.a.RUN_DIR = self.tmp.name
        self.a.DATA = self.tmp.name
        self.reports = []
        self.a.report = lambda applied, phase="idle", seconds=0, error=None, rescan=True: \
            self.reports.append((applied["rev"], applied["world"], phase, seconds))

    def tearDown(self):
        self.tmp.cleanup()

    def test_players_diff_uses_fixed_commands(self):
        self.a.apply_players([{"name": "Old", "op": True}, {"name": "Stay", "op": False}],
                             [{"name": "Stay", "op": True}, {"name": "New_1", "op": False}])
        rc = [c[4:] for c in self.cmds if c[:4] == ["docker", "exec", "mc", "rcon-cli"]]
        self.assertEqual(rc, [["op", "Stay"], ["whitelist", "add", "New_1"], ["deop", "Old"],
                              ["whitelist", "remove", "Old"]])

    def test_rcon_refuses_bad_names(self):
        with self.assertRaises(AssertionError):
            self.a.rcon("whitelist add", "a b")
        with self.assertRaises(AssertionError):
            self.a.rcon("stop", "")

    def test_switch_counts_down_then_restarts(self):
        cfg = {"rev": 2, "world": "two", "worlds": {"two": {"seed": "", "mode": "survival", "difficulty": "normal",
                                                          "level_type": "normal", "hardcore": False, "created": 0}},
               "players": [{"name": "Abc", "op": False}], "delete": []}
        applied = {"rev": 1, "world": "one", "players": cfg["players"]}
        new, err = self.a.apply(cfg, applied)
        self.assertEqual((new["world"], new["rev"], err), ("two", 2, None))
        says = [c[5] for c in self.cmds if c[4:5] == ["say"]]
        self.assertEqual(says[0], "Switching to Two in 30 seconds")
        self.assertIn("Switching to Two in 1 second", says)
        compose = [c[4] for c in self.cmds if c[:2] == ["docker", "compose"]]
        self.assertEqual(compose, ["stop", "up"])
        self.assertIn("LEVEL=two\n", open(self.a.WORLD_ENV).read())
        self.assertFalse(os.path.exists(self.a.BUSY))
        self.assertTrue(all(isinstance(c, list) for c in self.cmds))
        # Progress carries the new rev (picked up) and the old world until it restarts.
        self.assertEqual(self.reports[0], (2, "one", "warn", 30))
        self.assertIn((2, "one", "stopping", 0), self.reports)
        self.assertIn((2, "two", "starting", 0), self.reports)
        self.assertTrue(os.path.isfile(os.path.join(self.tmp.name, "two", self.a.MARKER)))

    def test_countdown_when_player_count_unknown(self):
        real = self.a.run

        def no_monitor(args, timeout=120):
            r = real(args, timeout)
            if "mc-monitor" in args:
                r.returncode = 1
            return r
        self.a.run = no_monitor
        cfg = {"rev": 2, "world": "two", "worlds": {}, "players": [], "delete": []}
        self.a.apply(cfg, {"rev": 1, "world": "one", "players": []})
        self.assertTrue(any(c[4:5] == ["say"] for c in self.cmds))


class Render(unittest.TestCase):
    def setUp(self):
        self.a = load_agent()
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.a.WORLD_ENV, self.a.APPLIED, self.a.RUN_DIR, self.a.DATA = (
            os.path.join(d, "world.env"), os.path.join(d, "applied.json"), d, os.path.join(d, "data"))
        os.mkdir(self.a.DATA)
        self.a.time.sleep = lambda s: None

    def tearDown(self):
        self.tmp.cleanup()

    def fail_metadata(self, *a, **k):
        raise OSError("metadata down")

    def test_metadata_failure_keeps_previous_world_env(self):
        env = "LEVEL=keep\nWHITELIST=Abc,Def\nOPS=Abc\n"
        open(self.a.WORLD_ENV, "w").write(env)
        os.makedirs(os.path.join(self.a.DATA, "old"))
        open(os.path.join(self.a.DATA, "old", "level.dat"), "w").close()
        self.a.get_attributes = self.fail_metadata
        self.a.do_render(tries=2)
        self.assertEqual(open(self.a.WORLD_ENV).read(), env)             # untouched
        self.assertTrue(os.path.isdir(os.path.join(self.a.DATA, "old")))  # nothing deleted
        applied = self.a.load_applied()
        self.assertEqual((applied["rev"], applied["world"]), (-1, "keep"))
        self.assertEqual(applied["players"], [{"name": "Abc", "op": True}, {"name": "Def", "op": False}])

    def test_world_refused_at_boot_is_reported(self):
        import json
        os.makedirs(os.path.join(self.a.DATA, "journeymap"))  # a mod's folder, no level.dat, no marker
        attrs = {"mc-defaults": json.dumps({"world": "world", "players": []}),
                 "mc-config": json.dumps({"v": 1, "rev": 4, "world": "journeymap",
                                          "worlds": {"journeymap": {}, "world": {}}})}
        self.a.get_attributes = lambda *a, **k: (attrs, "e")
        self.a.do_render()
        self.assertIn("LEVEL=world\n", open(self.a.WORLD_ENV).read())
        applied = self.a.load_applied()
        self.assertEqual((applied["rev"], applied["world"], applied["error"]), (4, "world", "world_refused"))
        # The running agent reports it straight away, as an error phase.
        reports = []
        self.a.report = lambda ap, phase="idle", seconds=0, error=None, rescan=True: reports.append((phase, error))
        self.a.ARMED = self.a.WORLD_ENV  # exists
        # do_run starts the backup watcher on a daemon thread. Nothing stops it, and with sleep
        # stubbed out it spins, writing into the temp folder while tearDown removes it and
        # sending reports into other tests. This test isn't about it, so it doesn't run here.
        self.a.BackupWatch.run = lambda watch: None
        # The same goes for the positions thread: left running it asks the metadata server
        # (a real DNS lookup) round and round, and prints into every later test.
        self.a.positions_loop = lambda: None

        class Stop(Exception):
            pass

        def stop(*a, **k):
            raise Stop()
        self.a.get_attributes = stop
        with self.assertRaises(Stop):
            self.a.do_run()
        self.assertEqual(reports, [("error", "world_refused")])

    def test_report_sends_only_fixed_codes(self):
        sent = []

        class Resp:
            def read(self):
                return b""
        real = self.a.urllib.request.urlopen
        self.a.urllib.request.urlopen = lambda req, timeout=10: sent.append(req.data) or Resp()
        self.a.MNT = self.tmp.name
        try:
            self.a.report({"rev": 1, "world": "w"}, "error", error="free text <b>")
        finally:
            self.a.urllib.request.urlopen = real
        import json
        self.assertEqual(json.loads(sent[0])["error"], "apply_failed")

    def test_metadata_failure_on_first_boot_refuses_to_guess(self):
        self.a.get_attributes = self.fail_metadata
        with self.assertRaises(SystemExit):
            self.a.do_render(tries=1)
        self.assertFalse(os.path.exists(self.a.WORLD_ENV))

    def test_render_from_metadata(self):
        import json
        self.a.get_attributes = lambda *a, **k: ({"mc-defaults": json.dumps(
            {"world": "world", "players": [{"name": "Abc", "op": True}]})}, "e")
        self.a.do_render()
        self.assertIn("LEVEL=world\nMODE=survival", open(self.a.WORLD_ENV).read())
        self.assertTrue(os.path.isfile(os.path.join(self.a.DATA, "world", self.a.MARKER)))


class RecordRequired(unittest.TestCase):
    """vm.tf sets mc-settings-record=required: the start page pushes mc-config before every start,
    so a boot without it (a VM Terraform replaced and booted) waits for it, never for mc-defaults."""

    def setUp(self):
        self.a = load_agent()
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.a.WORLD_ENV, self.a.APPLIED, self.a.RUN_DIR, self.a.DATA = (
            os.path.join(d, "world.env"), os.path.join(d, "applied.json"), d, os.path.join(d, "data"))
        os.mkdir(self.a.DATA)
        self.a.time.sleep = lambda s: None
        self.cmds = []
        self.a.run = lambda cmd, timeout=None, **kw: self.cmds.append(cmd)
        import json
        self.defaults = json.dumps({"world": "world", "players": [{"name": "Seed_Player", "op": True}]})
        self.saved = json.dumps({"v": 1, "rev": 9, "gen": 1234, "world": "world", "worlds": {"world": {}},
                                 "players": [{"name": "OwnerName", "op": True}], "delete": []})

    def tearDown(self):
        self.tmp.cleanup()

    def test_waits_for_the_pages_settings_and_never_renders_the_seeds(self):
        polls = []

        def attrs(etag=None, wait=55):
            polls.append(etag)
            base = {"mc-defaults": self.defaults, "mc-settings-record": "required"}
            if len(polls) >= 3:     # the page pushes it (someone opened the page, or pressed Start)
                base["mc-config"] = self.saved
            return base, f"e{len(polls)}"
        self.a.get_attributes = attrs
        self.a.do_render()
        env = open(self.a.WORLD_ENV).read()
        self.assertIn("WHITELIST=OwnerName", env)
        self.assertNotIn("Seed_Player", env)
        self.assertEqual(polls[1:], ["e1", "e2"])      # long-polls, from the etag it has
        self.assertEqual(self.a.load_applied()["rev"], 9)
        self.assertEqual(self.cmds, [])

    def test_powers_off_when_they_never_come(self):
        self.a.get_attributes = lambda etag=None, wait=55: (
            {"mc-defaults": self.defaults, "mc-settings-record": "required"}, "e")
        self.a.SETTINGS_WAIT = 0
        with self.assertRaises(SystemExit):
            self.a.do_render()
        self.assertFalse(os.path.exists(self.a.WORLD_ENV))
        self.assertIn(["systemctl", "poweroff"], self.cmds)

    def test_an_invalid_mc_config_waits_too(self):
        n = []

        def attrs(etag=None, wait=55):
            n.append(1)
            return ({"mc-defaults": self.defaults, "mc-settings-record": "required",
                     "mc-config": self.saved if len(n) > 1 else '{"v": 2}'}, "e")
        self.a.get_attributes = attrs
        self.a.do_render()
        self.assertNotIn("Seed_Player", open(self.a.WORLD_ENV).read())

    def test_without_the_flag_the_seeds_still_start_a_first_install(self):
        self.a.get_attributes = lambda etag=None, wait=55: ({"mc-defaults": self.defaults}, "e")
        self.a.do_render()
        self.assertIn("WHITELIST=Seed_Player", open(self.a.WORLD_ENV).read())

    def test_the_running_agent_never_applies_the_seeds_when_mc_config_goes(self):
        applied = {"rev": 9, "world": "world", "players": [{"name": "OwnerName", "op": True}]}
        self.a.save_applied(applied)
        self.a.ARMED = self.a.WORLD_ENV
        open(self.a.WORLD_ENV, "w").write("LEVEL=world\n")
        self.a.BackupWatch.run = lambda watch: None
        self.a.positions_loop = lambda: None
        self.a.report = lambda *a, **k: None
        for name in ("boot_step", "stats_step", "logs_step", "container_running"):
            setattr(self.a, name, lambda *a, **k: False)
        self.a.map_step = lambda *a, **k: False
        applies = []
        self.a.apply = lambda cfg, ap: applies.append(cfg) or (ap, None)

        class Stop(Exception):
            pass
        calls = []

        def attrs(etag=None, wait=55):
            calls.append(1)
            if len(calls) > 2:
                raise Stop()
            return {"mc-defaults": self.defaults, "mc-settings-record": "required"}, "e"
        self.a.get_attributes = attrs
        with self.assertRaises(Stop):
            self.a.do_run()
        self.assertEqual(applies, [])


if __name__ == "__main__":
    unittest.main()
