import os
import tempfile
import unittest

from helpers import load_agent


class AgentFiles(unittest.TestCase):
    def setUp(self):
        self.a = load_agent()
        self.tmp = tempfile.TemporaryDirectory()
        self.data = self.tmp.name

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
        cfg = {"worlds": {"half": {}}}
        self.assertTrue(self.a.usable_target("real", cfg, self.data))
        self.assertTrue(self.a.usable_target("brand-new", cfg, self.data))
        self.assertTrue(self.a.usable_target("half", cfg, self.data))      # known, interrupted first start
        self.world("stray", level=False)
        self.assertFalse(self.a.usable_target("stray", cfg, self.data))    # unknown folder without level.dat
        self.assertFalse(self.a.usable_target("config", cfg, self.data))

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
        self.assertEqual(says[0], "Switching to world two in 30 seconds")
        self.assertIn("Switching to world two in 1 second", says)
        compose = [c[4] for c in self.cmds if c[:2] == ["docker", "compose"]]
        self.assertEqual(compose, ["stop", "up"])
        self.assertIn("LEVEL=two\n", open(self.a.WORLD_ENV).read())
        self.assertFalse(os.path.exists(self.a.BUSY))
        self.assertTrue(all(isinstance(c, list) for c in self.cmds))


if __name__ == "__main__":
    unittest.main()
