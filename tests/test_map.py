"""Web map: the VM side (change marker, pinned CLI, render command, bucket upload)
and the page side (map session cookie, what /map/ will and won't serve)."""

import hashlib
import importlib.util
import io
import json
import os
import re
import tempfile
import threading
import time
import unittest
import shutil
import subprocess
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from helpers import MOD_EMAIL, FakeCompute, FakeRequest, ROOT, id_token, load_agent, load_main

OWNER, FRIEND = "owner-token", "friend-token"
SHA = "e9aae0fbd58ab739e1e4e1f3f80fd26034d49ea5e807eddf5626cbe14651fa67"
IMAGE = "eclipse-temurin:25-jre@sha256:" + "d" * 64
MAP_META = {"enabled": True, "bucket": "mc-map-0a1b2c3d", "minutes": 10, "max_gb": 5, "version": "5.31",
            "sha256": SHA, "image": IMAGE, "mc_version": "26.4.1"}
SETTINGS = {"name": "<img src=x onerror=alert(1)>", "sorting": 99, "scripts": ["evil.js"],
            "hires": {"tileSize": [32, 32], "scale": [1, 1], "translate": [2, 2]},
            "lowres": {"tileSize": [500, 500], "lodFactor": 5, "lodCount": 3},
            "startPos": [0, 0], "skyColor": [0.49, 0.67, 1.0, 1.0], "voidColor": [0.0, 0.0, 0.0, 1.0],
            "ambientLight": 0.0, "skyLight": 1.0, "perspectiveView": True, "flatView": True, "freeFlightView": True}


# ============================================================ the VM agent

class AgentBase(unittest.TestCase):
    def setUp(self):
        self.a = load_agent()
        self.tmp = tempfile.TemporaryDirectory()
        t = self.tmp.name
        self.data, self.web, self.changed = t + "/data", t + "/map/web", t + "/mc-agent/changed"
        os.makedirs(self.data)
        self.a.MNT, self.a.DATA = t, self.data
        self.a.MAP_DIR, self.a.MAP_WEB = t + "/map", self.web
        self.a.STATE_DIR, self.a.CHANGED_DIR = t + "/mc-agent", self.changed
        self.a.MAP_PENDING, self.a.MAP_BUSY = t + "/mc-agent/map-upload-pending", t + "/mc-map.busy"
        self.a.MAP_ABORT = t + "/mc-map.abort"
        self.a.container_running = lambda: False   # never ask a real Docker
        self.logs = []
        self.a.log = self.logs.append
        self._urlopen = self.a.urllib.request.urlopen   # some tests replace it; urllib is shared

    def tearDown(self):
        self.a.urllib.request.urlopen = self._urlopen
        self.tmp.cleanup()

    def world(self, name, regions=("region",)):
        os.makedirs(os.path.join(self.data, name))
        open(os.path.join(self.data, name, "level.dat"), "w").close()
        for r in regions:
            os.makedirs(os.path.join(self.data, name, r))
            open(os.path.join(self.data, name, r, "r.0.0.mca"), "w").close()

    def put(self, rel, body=b"x"):
        path = os.path.join(self.web, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(body)
        return path


class MapSettings(AgentBase):
    def test_valid(self):
        m = self.a.parse_map(json.dumps(MAP_META))
        self.assertEqual((m["bucket"], m["minutes"], m["version"], m["mc_version"], m["max_gb"]),
                         ("mc-map-0a1b2c3d", 10, "5.31", "26.4.1", 5))

    def test_off_or_invalid_means_no_map(self):
        bad = [None, "", "not json", "[]", json.dumps(dict(MAP_META, enabled=False)),
               json.dumps(dict(MAP_META, enabled="true")),
               json.dumps(dict(MAP_META, bucket="Bad_Bucket/../x")), json.dumps(dict(MAP_META, bucket="a b")),
               json.dumps(dict(MAP_META, version="5.31; rm -rf /")), json.dumps(dict(MAP_META, version="../5")),
               json.dumps(dict(MAP_META, sha256=SHA[:-1])), json.dumps(dict(MAP_META, sha256=SHA.upper())),
               json.dumps(dict(MAP_META, image="img --privileged")), json.dumps(dict(MAP_META, image="-v/:/host")),
               json.dumps(dict(MAP_META, image="img\n")), json.dumps(dict(MAP_META, minutes=0)),
               json.dumps(dict(MAP_META, minutes=600)), json.dumps(dict(MAP_META, minutes=True)),
               json.dumps(dict(MAP_META, minutes="10")),
               # the Java image is only ever used pinned by digest
               json.dumps(dict(MAP_META, image="eclipse-temurin:25-jre")),
               json.dumps(dict(MAP_META, image="eclipse-temurin@sha256:" + "d" * 63)),
               json.dumps(dict(MAP_META, max_gb=0)), json.dumps(dict(MAP_META, max_gb=501)),
               json.dumps(dict(MAP_META, max_gb="5")), json.dumps(dict(MAP_META, max_gb=True)),
               json.dumps({k: v for k, v in MAP_META.items() if k != "max_gb"})]
        for raw in bad:
            self.assertIsNone(self.a.parse_map(raw), raw)

    def test_unusual_minecraft_version_is_left_to_bluemap(self):
        for v in ("LATEST", "26.1-pre1", "1.20.1 -x", 7):
            self.assertEqual(self.a.parse_map(json.dumps(dict(MAP_META, mc_version=v)))["mc_version"], "", v)


class ChangeMarker(AgentBase):
    def test_marker_lifecycle(self):
        self.world("alpha")
        self.world("beta")
        self.a.mark_changed("alpha")
        self.a.mark_changed("../escape")
        self.a.mark_changed("config")
        self.assertEqual(os.listdir(self.changed), ["alpha"])
        seen = self.a.changed_worlds()
        self.assertEqual(list(seen), ["alpha"])
        self.a.clear_changed(seen)
        self.assertEqual(self.a.changed_worlds(), {})

    def test_marker_touched_during_the_render_survives(self):
        self.world("alpha")
        self.a.mark_changed("alpha")
        seen = self.a.changed_worlds()
        os.utime(os.path.join(self.changed, "alpha"), ns=(1, seen["alpha"] + 5_000_000_000))
        self.a.clear_changed(seen)
        self.assertEqual(list(self.a.changed_worlds()), ["alpha"])

    def test_marker_of_a_deleted_world_is_dropped(self):
        os.makedirs(self.changed)
        open(os.path.join(self.changed, "gone"), "w").close()
        os.symlink("/etc/passwd", os.path.join(self.changed, "linked"))
        self.assertEqual(self.a.changed_worlds(), {})
        self.assertEqual(os.listdir(self.changed), ["linked"])

    def test_players_online_leave_a_marker(self):
        self.world("alpha")
        self.a.container_running = lambda: True
        self.a.online_players = lambda: 0
        self.a.note_players("alpha", every=0)
        self.assertEqual(self.a.changed_worlds(), {})
        self.a.online_players = lambda: None      # the server didn't answer: not evidence of play
        self.a.note_players("alpha", every=0)
        self.assertEqual(self.a.changed_worlds(), {})
        self.a.online_players = lambda: 2
        self.a.note_players("alpha", every=0)
        self.assertEqual(list(self.a.changed_worlds()), ["alpha"])

    def test_a_join_seen_in_the_log_leaves_a_marker_even_for_a_short_visit(self):
        self.world("alpha")
        self.a.container_running = lambda: True
        self.a.online_players = lambda: 0          # already gone again by the time we look
        self.a._joined[0] = True                   # set by stats_step() on a "joined the game" line
        self.a.note_players("alpha", every=3600)
        self.assertEqual(list(self.a.changed_worlds()), ["alpha"])
        self.assertFalse(self.a._joined[0])
        with open(os.path.join(ROOT, "scripts", "mc-agent.py")) as f:
            self.assertIn('if any(what == "joined" for _, what in events):\n            _joined[0] = True', f.read())

    def test_deleting_a_world_forgets_it(self):
        self.world("alpha")
        self.world("old")
        self.a.mark_changed("old")
        os.makedirs(self.web)
        self.assertTrue(self.a.delete_world("old", {"alpha"}, self.data))
        self.assertFalse(os.path.exists(os.path.join(self.changed, "old")))
        self.assertTrue(os.path.exists(self.a.MAP_PENDING))   # the next update removes its map


class Rendering(AgentBase):
    def test_world_maps_follow_the_region_folders(self):
        self.world("old-layout", regions=("region", "DIM-1/region"))
        self.world("new-layout", regions=("dimensions/minecraft/overworld/region", "dimensions/minecraft/the_end/region"))
        self.world("empty", regions=())
        self.assertEqual([(i, d) for i, d, _ in self.a.world_maps("old-layout")],
                         [("old-layout", "minecraft:overworld"), ("old-layout_nether", "minecraft:the_nether")])
        self.assertEqual([(i, d) for i, d, _ in self.a.world_maps("new-layout")],
                         [("new-layout", "minecraft:overworld"), ("new-layout_end", "minecraft:the_end")])
        self.assertEqual(self.a.world_maps("empty"), [])

    def test_config_is_regenerated_with_only_the_maps_to_render(self):
        cfg = os.path.join(self.tmp.name, "map", "config")
        os.makedirs(os.path.join(cfg, "maps"))
        open(os.path.join(cfg, "maps", "stale.conf"), "w").close()
        self.a.write_map_config([("alpha", "alpha", "minecraft:overworld", ""),
                                 ("alpha", "alpha_nether", "minecraft:the_nether", "ambient-light: 0.6\n")], cfg)
        self.assertEqual(sorted(os.listdir(os.path.join(cfg, "maps"))), ["alpha.conf", "alpha_nether.conf"])
        with open(os.path.join(cfg, "maps", "alpha_nether.conf")) as f:
            conf = f.read()
        self.assertIn('world: "/data/alpha"\ndimension: "minecraft:the_nether"\n', conf)
        with open(os.path.join(cfg, "core.conf")) as f:
            core = f.read()
        self.assertIn("accept-download: true", core)
        self.assertIn("metrics: false", core)
        with open(os.path.join(cfg, "webapp.conf")) as f:
            self.assertIn("enabled: false", f.read())   # the viewer is never generated on the VM
        self.assertTrue(os.path.isdir(os.path.join(cfg, "packs")))

    def test_docker_command_is_fixed_and_locked_down(self):
        m = self.a.parse_map(json.dumps(MAP_META))
        args = self.a.map_docker_args(m, self.a.MAP_DIR + "/cli/bluemap-5.31-cli.jar", 1000, 1000, 2048)
        self.assertEqual(args[:5], ["docker", "run", "--rm", "--name", "mc-map"])
        joined = " ".join(args)
        for flag in ("--user 1000:1000", "--cap-drop ALL", "--security-opt no-new-privileges", "--read-only",
                     "--memory 3072m", "--pids-limit 1024",
                     "--entrypoint java", self.data + ":/data:ro", "/bluemap-cli.jar:ro", "/map/config:ro"):
            self.assertIn(flag, joined)
        self.assertNotIn("--privileged", joined)
        self.assertNotIn("docker.sock", joined)
        image = args.index(IMAGE)
        self.assertEqual(args[image + 1:], ["-Xmx2048m", "-jar", "/bluemap-cli.jar", "-c", "/map/config",
                                            "-v", "26.4.1", "-r"])
        m["mc_version"] = ""
        self.assertEqual(self.a.map_docker_args(m, "/j.jar", 1000, 1000, 512)[-3:], ["-c", "/map/config", "-r"])

    def test_never_runs_as_root(self):
        st = os.stat(self.data)   # a root-owned /data falls back to uid 1000
        uid, gid = self.a.map_user(self.data)
        self.assertEqual((uid, gid), (st.st_uid or 1000, st.st_gid or 1000))
        self.assertNotEqual(uid, 0)

    def ready(self, free=50_000):
        """A render that could start: metadata rule in place, room on the disk, a verified CLI."""
        self.world("alpha")
        self.calls = []
        ok = type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        self.a.run = lambda args, timeout=120: self.calls.append(args[:3]) or ok
        self.a.ensure_cli = lambda m: self.a.MAP_DIR + "/cli/x.jar"
        self.a.free_mb = lambda path=None: free
        self.renders = []
        self.a.run_render = lambda args, seconds, guard: self.renders.append(args) or (0, "", None)
        return self.a.parse_map(json.dumps(MAP_META))

    def test_render_stopped_by_us_is_not_a_success_and_leaves_nothing_running(self):
        m = self.ready()
        self.a.run_render = lambda args, seconds, guard: (-9, "", "the time limit")
        self.assertFalse(self.a.render_maps(m, ["alpha"], time.time() + 600))
        self.assertEqual(self.calls[-1], ["docker", "rm", "-f"])
        self.assertIn("the time limit", self.logs[-1])

    def test_no_render_without_the_metadata_rule(self):
        m = self.ready()
        self.a.guard_ok = lambda: False
        self.assertFalse(self.a.render_maps(m, ["alpha"], time.time() + 600))
        self.assertEqual(self.renders, [])
        self.assertIn("metadata server", self.logs[-1])

    def test_metadata_rule_check_is_a_fixed_iptables_command(self):
        seen = []
        res = type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})
        self.a.run = lambda args, timeout=120: seen.append(args) or res()
        self.assertTrue(self.a.guard_ok())
        self.assertEqual(seen, [["iptables", "-w", "5", "-C", "DOCKER-USER", "-p", "tcp", "-d", "169.254.169.254",
                                 "!", "--dport", "53", "-j", "REJECT"]])
        res.returncode = 1                       # no such rule
        self.assertFalse(self.a.guard_ok())
        self.a.run = lambda args, timeout=120: None   # iptables missing or stuck
        self.assertFalse(self.a.guard_ok())

    def test_no_render_when_the_disk_is_nearly_full_or_the_map_is_over_its_limit(self):
        m = self.ready(free=self.a.MAP_MIN_FREE_MB - 1)
        self.assertFalse(self.a.render_maps(m, ["alpha"], time.time() + 600))
        self.assertEqual(self.renders, [])
        self.assertIn("free on the world disk", self.logs[-1])
        self.a.free_mb = lambda path=None: 50_000
        self.a.tree_mb = lambda path=None: 5001   # map_max_gb = 5
        self.assertFalse(self.a.render_maps(m, ["alpha"], time.time() + 600))
        self.assertEqual(self.renders, [])
        self.assertIn("map_max_gb", self.logs[-1])

    def test_disk_guard_watches_free_space_every_time_and_the_map_size_now_and_then(self):
        free, size, sized = [50_000], [100], []
        self.a.free_mb = lambda path=None: free[0]
        self.a.tree_mb = lambda path=None: sized.append(1) or size[0]
        guard = self.a.disk_guard(5)
        self.assertIsNone(guard())
        self.assertIsNone(guard())
        self.assertEqual(len(sized), 1)           # the walk over the map's files isn't repeated every 5 s
        free[0] = 2047
        self.assertIn("2047 MB free", guard())
        free[0], size[0] = 50_000, 6000
        self.a.MAP_SIZE_EVERY = 0
        self.assertIn("over its 5 GB limit", guard())

    def test_tree_size_counts_what_the_files_occupy_and_follows_no_links(self):
        os.makedirs(self.web)
        with open(os.path.join(self.web, "a.png"), "wb") as f:
            f.write(b"x" * 3_000_000)
        big = os.path.join(self.tmp.name, "outside")
        with open(big, "wb") as f:
            f.write(b"x" * 9_000_000)
        os.symlink(big, os.path.join(self.web, "link.png"))
        self.assertIn(self.a.tree_mb(self.a.MAP_DIR), (3, 4))

    def test_a_running_render_is_killed_when_the_guard_says_so(self):
        killed = []
        self.a.run = lambda args, timeout=120: killed.append(args)
        self.a.MAP_WATCH_EVERY = 0.1
        sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
        began = time.time()
        code, _, why = self.a.run_render(sleeper, 600, lambda: "only 5 MB free on the world disk")
        self.assertLess(time.time() - began, 10)
        self.assertEqual(why, "only 5 MB free on the world disk")
        self.assertNotEqual(code, 0)
        self.assertEqual(killed, [["docker", "kill", "mc-map"]])
        # ...at the time limit...
        code, _, why = self.a.run_render(sleeper, 0.2, lambda: None)
        self.assertEqual(why, "the time limit")
        # ...and when the server is starting again.
        open(self.a.MAP_ABORT, "w").close()
        code, _, why = self.a.run_render(sleeper, 600, lambda: None)
        self.assertEqual(why, "the server is starting again")
        os.remove(self.a.MAP_ABORT)
        # A render that ends by itself is left alone; its last output is kept for the log.
        code, out, why = self.a.run_render([sys.executable, "-c", "print('done'); raise SystemExit(3)"], 600, lambda: None)
        self.assertEqual((code, out.strip(), why), (3, "done", None))
        self.assertEqual(self.a.run_render(["/nonexistent/docker"], 600, lambda: None)[0], None)

    def test_a_world_switch_stops_the_render(self):
        ran = []
        self.a.run = lambda args, timeout=120: ran.append(args)
        self.a.stop_map_render()
        self.assertEqual(ran, [])                 # nothing is rendering
        open(self.a.MAP_BUSY, "w").close()
        self.a.stop_map_render()
        self.assertEqual(ran, [["docker", "kill", "mc-map"]])
        self.assertTrue(os.path.exists(self.a.MAP_ABORT))
        with open(os.path.join(ROOT, "scripts", "mc-agent.py")) as f:
            src = f.read()
        switch = src[src.index('report(picked, "stopping", rescan=False)'):]
        self.assertLess(switch.index("stop_map_render()"), switch.index('compose("up"'))

    def test_render_needs_time_and_a_verified_cli(self):
        m = self.ready()
        self.a.ensure_cli = lambda m: None
        self.assertFalse(self.a.render_maps(m, ["alpha"], time.time() + 600))
        self.assertEqual(self.renders, [])
        self.a.ensure_cli = lambda m: "/j.jar"
        self.assertFalse(self.a.render_maps(m, ["alpha"], time.time() + 5))
        self.assertEqual(self.renders, [])
        self.assertTrue(self.a.render_maps(m, ["alpha"], time.time() + 600))
        self.assertEqual(self.renders[0][:5], ["docker", "run", "--rm", "--name", "mc-map"])


class PinnedCli(AgentBase):
    def setUp(self):
        super().setUp()
        self.jar = b"PK-fake-bluemap-cli"
        self.m = dict(self.a.parse_map(json.dumps(MAP_META)), sha256=hashlib.sha256(self.jar).hexdigest())
        self.cli = os.path.join(self.tmp.name, "map", "cli")
        self.urls = []

    def serve(self, body):
        def urlopen(url, timeout=0):
            self.urls.append(url)
            return io.BytesIO(body)
        self.a.urllib.request.urlopen = urlopen

    def test_download_is_checked_against_the_pin(self):
        self.serve(self.jar)
        path = self.a.ensure_cli(self.m, self.cli)
        self.assertEqual(self.urls, ["https://github.com/BlueMap-Minecraft/BlueMap/releases/download/v5.31/bluemap-5.31-cli.jar"])
        with open(path, "rb") as f:
            self.assertEqual(f.read(), self.jar)
        self.serve(b"never fetched")
        self.assertEqual(self.a.ensure_cli(self.m, self.cli), path)   # already there and verified
        self.assertEqual(len(self.urls), 1)

    def test_wrong_download_is_refused(self):
        self.serve(b"something else")
        self.assertIsNone(self.a.ensure_cli(self.m, self.cli))
        self.assertEqual(os.listdir(self.cli), [])

    def test_tampered_jar_on_disk_is_replaced(self):
        os.makedirs(self.cli)
        path = os.path.join(self.cli, "bluemap-5.31-cli.jar")
        with open(path, "wb") as f:
            f.write(b"tampered")
        self.serve(self.jar)
        self.assertEqual(self.a.ensure_cli(self.m, self.cli), path)
        self.assertEqual(self.a.sha256_file(path), self.m["sha256"])


class FakeGcs:
    """A local stand-in for the three Cloud Storage calls the agent makes."""

    def __init__(self):
        self.objects, self.calls, self.auth = {}, [], set()
        outer = self

        class H(BaseHTTPRequestHandler):
            def _send(self, code, body=b"{}"):
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _q(self):
                u = urllib.parse.urlsplit(self.path)
                outer.auth.add(self.headers.get("Authorization"))
                return u.path, dict(urllib.parse.parse_qsl(u.query))

            def do_GET(self):
                _, q = self._q()
                names = sorted(n for n in outer.objects if n.startswith(q["prefix"]))
                start = int(q.get("pageToken", 0))
                page = names[start:start + 3]   # tiny pages: exercises nextPageToken
                body = {"items": [{"name": n, "size": str(len(outer.objects[n][0])),
                                   "updated": outer.objects[n][1]} for n in page]}
                if start + 3 < len(names):
                    body["nextPageToken"] = str(start + 3)
                self._send(200, json.dumps(body).encode())

            def do_POST(self):
                path, q = self._q()
                data = self.rfile.read(int(self.headers["Content-Length"]))
                assert path == "/upload/storage/v1/b/mc-map-0a1b2c3d/o" and q["uploadType"] == "media"
                outer.calls.append(("put", q["name"]))
                outer.objects[q["name"]] = (data, time.strftime("%Y-%m-%dT%H:%M:%S.999Z", time.gmtime(time.time() + 1)))
                self._send(200)

            def do_DELETE(self):
                path, _ = self._q()
                name = urllib.parse.unquote(path.rsplit("/", 1)[1])
                outer.calls.append(("del", name))
                self._send(204 if outer.objects.pop(name, None) else 404, b"")

            def log_message(self, *a):
                pass

        class Server(ThreadingHTTPServer):
            request_queue_size = 64   # the agent uploads on 8 threads at once

        self.server = Server(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Upload(AgentBase):
    def setUp(self):
        super().setUp()
        self.gcs = FakeGcs()
        self.a.GCS = self.gcs.url
        self.bucket = self.a.Bucket("mc-map-0a1b2c3d")
        self.bucket.token = lambda: "vm-token"

    def tearDown(self):
        self.gcs.close()
        super().tearDown()

    def render(self):
        self.put("maps/alpha/settings.json", b"{}")
        self.put("maps/alpha/textures.json.gz", b"tex")
        self.put("maps/alpha/tiles/0/x-1/2/z3/4.prbm.gz", b"hires")
        self.put("maps/alpha/tiles/1/x0/z-1.png", b"lowres")
        self.put("maps/alpha_nether/settings.json", b"{}")

    def test_upload_does_not_follow_a_link_that_appeared_after_listing(self):
        self.render()
        tile = os.path.join(self.web, "maps/alpha/tiles/1/x0/z-1.png")
        os.remove(tile)
        os.symlink(os.path.join(self.web, "maps/alpha/settings.json"), tile)
        with self.assertRaises(OSError):
            self.bucket.upload("maps/alpha/tiles/1/x0/z-1.png", tile)
        self.assertEqual(self.gcs.objects, {})

    def test_only_expected_files_are_uploaded(self):
        self.render()
        self.put("maps/alpha/rstate/x0/z0.chunks.dat")          # BlueMap's own bookkeeping
        self.put("maps/alpha/live/markers.json", b"{}")
        self.put("maps/alpha/index.html", b"<script>")
        self.put("maps/alpha/tiles/0/x1/z1.js", b"alert(1)")
        self.put("maps/alpha/tiles/1/x1/z1.png", b"")           # empty
        self.put("maps/Bad Name/settings.json", b"{}")
        self.put("index.html", b"<script>")
        os.symlink("/etc/passwd", os.path.join(self.web, "maps/alpha/tiles/1/x0/z9.png"))
        os.symlink(self.data, os.path.join(self.web, "maps/linked"))
        self.assertEqual(sorted(self.a.local_map_files(self.web)), [
            "maps/alpha/settings.json", "maps/alpha/textures.json.gz", "maps/alpha/tiles/0/x-1/2/z3/4.prbm.gz",
            "maps/alpha/tiles/1/x0/z-1.png", "maps/alpha_nether/settings.json"])

    def test_sync_uploads_then_only_changes_then_removes(self):
        self.render()
        self.assertTrue(self.a.sync_bucket(self.bucket, time.time() + 60, self.web))
        self.assertEqual(sorted(self.gcs.objects), sorted(self.a.local_map_files(self.web)))
        self.assertEqual(self.gcs.objects["maps/alpha/tiles/0/x-1/2/z3/4.prbm.gz"][0], b"hires")
        self.assertEqual(self.gcs.auth, {"Bearer vm-token"})
        puts = [n for kind, n in self.gcs.calls if kind == "put"]
        self.assertEqual({n.endswith("/settings.json") for n in puts[-2:]}, {True})   # settings go last
        self.gcs.calls.clear()

        self.assertTrue(self.a.sync_bucket(self.bucket, time.time() + 60, self.web))   # nothing changed
        self.assertEqual(self.gcs.calls, [])

        path = self.put("maps/alpha/tiles/1/x0/z-1.png", b"lowres-2")                  # redrawn tile
        os.utime(path, (time.time() + 10, time.time() + 10))
        os.remove(os.path.join(self.web, "maps/alpha_nether/settings.json"))           # map gone
        self.gcs.objects["maps/stray.html"] = (b"<script>", "2020-01-01T00:00:00Z")    # not ours: removed
        self.assertTrue(self.a.sync_bucket(self.bucket, time.time() + 60, self.web))
        self.assertEqual(sorted(self.gcs.calls), [("del", "maps/alpha_nether/settings.json"), ("del", "maps/stray.html"),
                                                  ("put", "maps/alpha/tiles/1/x0/z-1.png")])
        self.assertEqual(self.gcs.objects["maps/alpha/tiles/1/x0/z-1.png"][0], b"lowres-2")

    def test_out_of_time_stops_without_deleting(self):
        self.render()
        self.gcs.objects["maps/old/settings.json"] = (b"{}", "2020-01-01T00:00:00Z")
        self.assertFalse(self.a.sync_bucket(self.bucket, time.time() - 1, self.web))
        self.assertEqual(self.gcs.calls, [])

    def test_failed_listing_is_not_success(self):
        self.render()
        self.a.GCS = "http://127.0.0.1:1"
        self.assertFalse(self.a.sync_bucket(self.bucket, time.time() + 60, self.web))

    def test_maps_of_deleted_worlds_are_pruned(self):
        self.world("alpha")
        self.render()
        self.put("maps/gone/settings.json", b"{}")
        self.put("maps/gone_end/tiles/1/x0/z0.png")
        self.a.prune_maps(self.web, self.data)
        self.assertEqual(sorted(os.listdir(os.path.join(self.web, "maps"))), ["alpha", "alpha_nether"])


class MapStep(AgentBase):
    def setUp(self):
        super().setUp()
        self.world("alpha")
        self.a.get_attributes = lambda etag=None, wait=55: ({"mc-map": json.dumps(MAP_META)}, "e")
        self.a.load_applied = lambda: None
        self.rendered, self.synced, self.phases = [], [], []
        self.render_ok = self.sync_ok = True

        def render(m, worlds, until):
            self.rendered.append((worlds, round(until - time.time())))
            self.phases.append(self.a.map_busy())
            return self.render_ok
        self.a.render_maps = render
        self.a.sync_bucket = lambda bucket, deadline, web=None: self.synced.append(bucket.bucket) or self.sync_ok

    def test_nothing_changed_means_no_render(self):
        self.a.do_map()
        self.assertEqual((self.rendered, self.synced), ([], []))

    def test_map_off_does_nothing(self):
        self.a.mark_changed("alpha")
        self.a.get_attributes = lambda etag=None, wait=55: ({}, "e")
        self.a.do_map()
        self.assertEqual((self.rendered, self.synced), ([], []))
        self.assertEqual(list(self.a.changed_worlds()), ["alpha"])

    def test_success_clears_the_marker(self):
        self.a.mark_changed("alpha")
        self.a.do_map()
        self.assertEqual(self.rendered[0][0], ["alpha"])
        # 10-minute box: stop 30 s early, keep 3 minutes for the upload.
        self.assertLessEqual(self.rendered[0][1], 10 * 60 - 30 - 180)
        self.assertEqual(self.synced, ["mc-map-0a1b2c3d"])
        self.assertEqual(self.phases, [True])                 # shown as "updating map" meanwhile
        self.assertFalse(self.a.map_busy())
        self.assertEqual(self.a.changed_worlds(), {})
        self.assertFalse(os.path.exists(self.a.MAP_PENDING))

    def test_unfinished_render_keeps_the_marker_but_uploads_what_exists(self):
        self.a.mark_changed("alpha")
        self.render_ok = False
        self.a.do_map()
        self.assertEqual(self.synced, ["mc-map-0a1b2c3d"])
        self.assertEqual(list(self.a.changed_worlds()), ["alpha"])

    def test_unfinished_upload_is_retried_next_time(self):
        self.a.mark_changed("alpha")
        self.sync_ok = False
        self.a.do_map()
        self.assertEqual(list(self.a.changed_worlds()), ["alpha"])
        self.assertTrue(os.path.exists(self.a.MAP_PENDING))
        self.a.clear_changed(self.a.changed_worlds())
        self.sync_ok = True
        self.rendered.clear()
        self.a.do_map()                                       # no marker, but an upload is pending
        self.assertEqual(self.rendered, [])
        self.assertEqual(len(self.synced), 2)
        self.assertFalse(os.path.exists(self.a.MAP_PENDING))

    def test_never_renders_beside_a_running_server(self):
        self.a.mark_changed("alpha")
        self.a.container_running = lambda: True
        self.a.do_map()
        self.assertEqual((self.rendered, self.synced), ([], []))
        self.assertEqual(list(self.a.changed_worlds()), ["alpha"])

    def test_an_old_stop_request_does_not_stop_the_next_render(self):
        self.a.mark_changed("alpha")
        open(self.a.MAP_ABORT, "w").close()
        self.a.do_map()
        self.assertEqual(len(self.rendered), 1)
        self.assertFalse(os.path.exists(self.a.MAP_ABORT))

    def test_a_crash_never_escapes(self):
        self.a.mark_changed("alpha")

        def boom(*a, **k):
            raise RuntimeError("boom")
        self.a.render_maps = boom
        self.a.do_map()                                       # must return so the VM powers off
        self.assertFalse(self.a.map_busy())

    def test_report_shows_the_map_phase(self):
        sent = []

        class Resp:
            def read(self):
                return b""
        self.a.urllib.request.urlopen = lambda req, timeout=0: sent.append(json.loads(req.data)) or Resp()
        self.a.report({"rev": 1, "world": "alpha"})
        self.a._touch(self.a.MAP_BUSY)
        self.a.report({"rev": 1, "world": "alpha"})
        self.assertEqual([s["phase"] for s in sent], ["idle", "map"])


# ============================================================ the page function

def call(main, method, path, key=None, body=None, cookie=None, signed_in=True):
    """One request. The owner key comes with a valid Google sign-in unless signed_in=False."""
    cookies = {main.MAP_COOKIE: cookie} if cookie else {}
    gtoken = id_token() if key == OWNER and signed_in else None
    out, code, headers = main.page(FakeRequest(method, path, key, body, cookies=cookies, gtoken=gtoken))
    return code, out, headers


class PageBase(unittest.TestCase):
    env = {"MAP_BUCKET": "mc-map-0a1b2c3d", "FRIENDS_CAN_SWITCH": "false"}

    def setUp(self):
        self.main = load_main(**self.env)
        self.main.ping_cached = lambda host, port: None
        self.compute = FakeCompute(self.main)
        self.index = {"world": "2026-12-24T05:42:30.123Z", "world_nether": "2026-12-24T05:42:31Z",
                      "other": "2026-12-20T00:00:00Z"}
        self.objects = {"maps/world/settings.json": json.dumps(SETTINGS).encode(),
                        "maps/world/textures.json.gz": b"\x1f\x8btextures",
                        "maps/world/tiles/0/x-1/2/z3/4.prbm.gz": b"\x1f\x8bhires",
                        "maps/world/tiles/1/x0/z-1.png": b"\x89PNG",
                        "maps/other/settings.json": json.dumps(SETTINGS).encode()}
        self.reads, self.lists = [], []

        def api(method, url, timeout=15, **kw):
            if url == self.main.GCS_OBJECTS:
                self.lists.append(kw.get("params"))
                return {"items": [{"name": f"maps/{i}/settings.json", "updated": ts} for i, ts in self.index.items()]
                        + [{"name": "maps/../x/settings.json", "updated": "x"}, {"name": 5}, "junk"]}
            return self.compute(method, url, timeout, **kw)

        def gcs_read(name):
            self.reads.append(name)
            if name not in self.objects:
                raise self.main.NotFound(name)
            return self.objects[name]
        self.main._api = api
        self.main.gcs_read = gcs_read

    def session(self, key=FRIEND, signed_in=True):
        code, _, headers = call(self.main, "POST", "/api/map/session", key, signed_in=signed_in)
        self.assertEqual(code, 200)
        return headers["Set-Cookie"].split(";")[0].split("=", 1)[1]


class MapSession(PageBase):
    def test_session_needs_a_key_and_sets_a_locked_down_cookie(self):
        self.assertEqual(call(self.main, "POST", "/api/map/session")[0], 404)
        self.assertEqual(call(self.main, "POST", "/api/map/session", "nope")[0], 404)
        self.assertEqual(call(self.main, "GET", "/api/map/session", FRIEND)[0], 404)
        code, body, headers = call(self.main, "POST", "/api/map/session", FRIEND)
        self.assertEqual((code, json.loads(body)["ok"]), (200, True))
        cookie = headers["Set-Cookie"]
        for attr in ("__Secure-mc-map=v1.f.", "; Path=/map", "; Secure", "; HttpOnly", "; SameSite=Strict",
                     "; Max-Age=43200"):
            self.assertIn(attr, cookie)
        for secret in (OWNER, FRIEND):
            self.assertNotIn(secret, cookie)
        self.assertNotIn("Set-Cookie", call(self.main, "GET", "/api/status", FRIEND)[2])

    def test_map_needs_a_valid_session(self):
        good = self.session()
        self.assertEqual(call(self.main, "GET", "/map/", cookie=good)[0], 200)
        body, exp, mac = good.rsplit(".", 2)[0], good.split(".")[2], good.rsplit(".", 1)[1]
        forged_owner = good.replace("v1.f.", "v1.o.")
        later = good.replace(exp, str(int(exp) + 999))
        other_world = good.replace(".world.", ".other.")
        bad = [None, "", "x", good[:-1], good + "0", forged_owner, later, other_world, good.upper(),
               f"v1.f.{exp}.world." + "0" * 64, "v1.f." + "9" * 10 + ".world." + mac, "a" * 5000, good + "\n"]
        for cookie in bad:
            for path in ("/map/", "/map", "/map/settings.json", "/map/maps/world/tiles/1/x0/z-1.png",
                         "/map/assets/index-C9G9M4iE.js"):
                code, out, _ = call(self.main, "GET", path, cookie=cookie)
                self.assertEqual((code, json.loads(out)), (404, {"error": "Not found."}), (cookie, path))
        self.assertEqual(self.reads, [])
        # A key in the X-Key header is not a map session, and a map session is not a key.
        self.assertEqual(call(self.main, "GET", "/map/", OWNER)[0], 404)
        self.assertEqual(self.main.page(FakeRequest("GET", "/api/status", good))[1], 404)
        self.assertEqual(self.main.page(FakeRequest("GET", "/api/status", cookies={self.main.MAP_COOKIE: good}))[1], 404)

    def test_session_expires(self):
        good = self.session()
        real = self.main.time.time
        self.main.time.time = lambda: real() + 12 * 3600 + 1
        try:
            self.assertEqual(call(self.main, "GET", "/map/", cookie=good)[0], 404)
        finally:
            self.main.time.time = real

    def test_owner_key_without_sign_in_gets_a_friend_session(self):
        self.assertTrue(self.session(OWNER).startswith("v1.o."))
        cookie = self.session(OWNER, signed_in=False)
        self.assertTrue(cookie.startswith("v1.f."))
        self.assertEqual(json.loads(call(self.main, "GET", "/map/settings.json", cookie=cookie)[1])["maps"],
                         ["world", "world_nether"])
        self.assertEqual(call(self.main, "GET", "/map/maps/other/settings.json", cookie=cookie)[0], 404)

    def test_owner_sessions_stop_when_sign_in_is_turned_off(self):
        owner = self.session(OWNER)
        self.main.SIGNIN_READY = False
        self.assertEqual(call(self.main, "GET", "/map/", cookie=owner)[0], 404)

    def test_rotating_a_key_ends_its_sessions(self):
        friend, owner = self.session(FRIEND), self.session(OWNER)
        self.main.START_TOKEN = "a-new-friend-token"
        self.assertEqual(call(self.main, "GET", "/map/", cookie=friend)[0], 404)
        self.assertEqual(call(self.main, "GET", "/map/", cookie=owner)[0], 200)

    def test_map_only_answers_get(self):
        good = self.session()
        for method in ("POST", "PUT", "DELETE", "HEAD"):
            self.assertEqual(call(self.main, method, "/map/", cookie=good)[0], 404, method)


class MapServing(PageBase):
    def get(self, path, key=FRIEND):
        return call(self.main, "GET", path, cookie=self.session(key))

    def test_viewer_shell_and_code_come_from_the_function(self):
        code, body, h = self.get("/map/")
        self.assertEqual((code, h["Content-Type"]), (200, "text/html; charset=utf-8"))
        self.assertEqual(h["Content-Security-Policy"], self.main.MAP_CSP)
        self.assertIn("accounts.google.com", self.main.CSP)     # sign-in is on for the start page...
        for word in ("unsafe", "google", "http", "*"):          # ...but /map/ allows this origin only
            self.assertNotIn(word, h["Content-Security-Policy"])
        self.assertIn("script-src 'self';", h["Content-Security-Policy"])
        self.assertEqual(h["Cache-Control"], "no-store")
        html = body.decode()
        for ref in re.findall(r'(?:src|href)="\./([^"]+)"', html):
            code, _, h = self.get("/map/" + ref)
            self.assertEqual(code, 200, ref)
            self.assertEqual(h["X-Content-Type-Options"], "nosniff")
        self.assertEqual(self.get("/map/assets/index-C9G9M4iE.js")[2]["Content-Type"], "text/javascript; charset=utf-8")
        self.assertEqual(self.get("/map/lang/en.conf")[2]["Content-Type"], "text/plain; charset=utf-8")
        self.assertEqual(self.reads, [])     # none of it touched the bucket
        code, _, h = self.get("/map")
        self.assertEqual((code, h["Location"]), (308, "/map/"))

    def test_shell_has_no_inline_code_and_loads_our_shim_first(self):
        with open(os.path.join(ROOT, "functions", "map", "index.html")) as f:
            html = f.read()
        self.assertNotRegex(html, r"<script(?![^>]*\ssrc=)")
        self.assertNotRegex(html, r"<style|\sstyle=|\son[a-z]+=|https?://")
        self.assertLess(html.index("./shell.js"), html.index("./assets/index-"))

    def test_shell_adds_a_way_back_and_the_esc_hint(self):
        js = self.get("/map/shell.js")[1].decode()
        css = self.get("/map/shell.css")[1].decode()
        self.assertIn("Back to start page", js)
        self.assertIn("Press Esc to release the mouse", js)
        self.assertIn('"pointerlockchange"', js)
        self.assertIn("#mc-back", css)
        self.assertIn("#mc-esc[hidden]", css)
        for bad in ("innerHTML", "eval(", ".style.", "X-Key", "#k="):   # no markup, no inline style, never the key
            self.assertNotIn(bad, js)
        with open(os.path.join(ROOT, "functions", "static", "app.js")) as f:
            self.assertIn('sessionStorage.setItem("mc-map-from", String(history.length))', f.read())

    def test_viewer_settings_list_only_allowed_maps(self):
        code, body, h = self.get("/map/settings.json")
        s = json.loads(body)
        self.assertEqual((code, h["Content-Type"], s["maps"]), (200, "application/json", ["world", "world_nether"]))
        self.assertEqual((s["scripts"], s["styles"], s["mapDataRoot"], s["liveDataRoot"]), ([], [], "maps", "maps"))
        owner = json.loads(self.get("/map/settings.json", OWNER)[1])
        self.assertEqual(owner["maps"], ["world", "world_nether", "other"])   # current world first
        self.assertEqual(len(self.lists), 1)                                  # one cached listing
        self.assertEqual(self.lists[0]["matchGlob"], "maps/*/settings.json")

    def test_friend_sees_only_the_current_world(self):
        self.assertEqual(self.get("/map/maps/world/settings.json")[0], 200)
        self.reads.clear()
        for path in ("/map/maps/other/settings.json", "/map/maps/other/tiles/1/x0/z0.png",
                     "/map/maps/other/live/markers.json"):
            self.assertEqual(self.get(path)[0], 404, path)
        self.assertEqual(self.reads, [])
        self.assertEqual(self.get("/map/maps/other/settings.json", OWNER)[0], 200)

    def test_map_settings_are_rebuilt_not_passed_through(self):
        code, body, h = self.get("/map/maps/world/settings.json")
        s = json.loads(body)
        self.assertEqual((code, h["Content-Type"], s["name"], s["sorting"]), (200, "application/json", "world", 0))
        self.assertNotIn("scripts", s)
        self.assertNotIn("onerror", body)
        self.assertEqual(s["lowres"], SETTINGS["lowres"])
        self.objects["maps/world_nether/settings.json"] = self.objects["maps/world/settings.json"]
        self.assertEqual(json.loads(self.get("/map/maps/world_nether/settings.json")[1])["name"], "world (Nether)")
        for broken in (b"not json", b"[]", json.dumps(dict(SETTINGS, skyColor=["red"])).encode(),
                       json.dumps(dict(SETTINGS, hires={"tileSize": [32, "32"]})).encode(),
                       json.dumps(dict(SETTINGS, startPos=[0, 1e99])).encode(),
                       json.dumps(dict(SETTINGS, flatView="yes")).encode()):
            self.objects["maps/world/settings.json"] = broken
            self.assertEqual(self.get("/map/maps/world/settings.json")[0], 404, broken)

    def test_tiles_and_textures_have_fixed_types(self):
        code, body, h = self.get("/map/maps/world/tiles/0/x-1/2/z3/4.prbm")
        self.assertEqual((code, body, h["Content-Type"], h["Content-Encoding"]),
                         (200, b"\x1f\x8bhires", "application/octet-stream", "gzip"))
        code, body, h = self.get("/map/maps/world/tiles/1/x0/z-1.png")
        self.assertEqual((code, h["Content-Type"]), (200, "image/png"))
        self.assertNotIn("Content-Encoding", h)
        code, body, h = self.get("/map/maps/world/textures.json")
        self.assertEqual((code, h["Content-Type"], h["Content-Encoding"]), (200, "application/json", "gzip"))
        self.assertEqual(self.reads[-3:], ["maps/world/tiles/0/x-1/2/z3/4.prbm.gz", "maps/world/tiles/1/x0/z-1.png",
                                           "maps/world/textures.json.gz"])
        for _, _, h in (self.get("/map/maps/world/tiles/1/x0/z-1.png"), self.get("/map/maps/world/textures.json")):
            self.assertEqual(h["X-Content-Type-Options"], "nosniff")
            self.assertEqual(h["Cross-Origin-Resource-Policy"], "same-origin")
            self.assertTrue(h["Cache-Control"].startswith("private"))
            self.assertEqual(h["Content-Security-Policy"], self.main.MAP_CSP)

    def test_missing_tile_is_an_empty_answer(self):
        code, body, _ = self.get("/map/maps/world/tiles/1/x9/z9.png")
        self.assertEqual((code, body), (204, b""))
        self.assertEqual(self.get("/map/maps/world/textures.json")[0], 200)
        del self.objects["maps/world/textures.json.gz"]
        self.assertEqual(self.get("/map/maps/world/textures.json")[0], 404)

    def test_markers_and_players_never_come_from_the_bucket(self):
        self.objects["maps/world/live/markers.json"] = b'{"x":{"markers":{"m":{"type":"html","html":"<img onerror=alert(1)>"}}}}'
        self.objects["maps/world/live/players.json"] = b'{"players":[{"name":"SecretPlayer"}]}'
        self.reads.clear()
        for path in ("/map/maps/world/live/markers.json", "/map/maps/world/live/players.json"):
            code, body, h = self.get(path)
            self.assertEqual((code, body, h["Content-Type"]), (200, b"{}", "application/json"))
        self.assertEqual(self.reads, [])

    def test_nothing_else_is_reachable(self):
        self.objects.update({"maps/world/index.html": b"<script>", "maps/world/evil.js": b"alert(1)",
                             "maps/world/tiles/0/x1/z1.js": b"alert(1)", "maps/world/rstate/x0/z0.tiles.dat": b"x",
                             "index.html": b"<script>", "maps/world/live/sse": b"x"})
        self.reads.clear()
        paths = ["/map/index.html", "/map/maps/world/index.html", "/map/maps/world/evil.js",
                 "/map/maps/world/tiles/0/x1/z1.js", "/map/maps/world/rstate/x0/z0.tiles.dat",
                 "/map/maps/world/live/sse", "/map/maps/world/../other/settings.json", "/map/maps/../../main.py",
                 "/map/../main.py", "/map/assets/../index.html", "/map/assets/steve.png", "/map/sql.php",
                 "/map/maps/world/tiles/1/x0/z-1.png.gz", "/map/maps/world/tiles/0/x0/z0.png",
                 "/map/maps/world/tiles/1/x0/z0.prbm", "/map/maps/world/tiles/1/x--1/z0.png",
                 "/map/maps/world/tiles/1/x12/z0.png", "/map/maps/world/tiles/1/x0/z0.png/",
                 "/map/maps/WORLD/settings.json", "/map/maps/world%2F..%2Fother/settings.json",
                 "/map/maps/world/settings.json\n", "/map/maps/world/assets/playerheads/a.png", "/map//", "/mapx"]
        for path in paths:
            self.assertEqual(self.get(path)[0], 404, path)
        self.assertEqual(self.reads, [])

    def test_bucket_trouble_is_a_plain_error(self):
        def broken(name):
            raise self.main.ComputeError("HTTP 500: secret detail")
        self.main.gcs_read = broken
        code, body, _ = self.get("/map/maps/world/tiles/1/x0/z-1.png")
        self.assertEqual(code, 502)
        self.assertNotIn("secret detail", body)

    def test_status_says_whether_the_current_world_has_a_map(self):
        st = json.loads(call(self.main, "GET", "/api/status", FRIEND)[1])
        self.assertEqual(st["map"], {"updated": 1798090950})
        self.assertNotIn("other", json.dumps(st))             # other worlds' names stay owner-only
        self.index.pop("world")
        self.main._map_index[0] = 0
        self.assertEqual(json.loads(call(self.main, "GET", "/api/status", FRIEND)[1])["map"], {"updated": None})

    def test_listing_failure_keeps_the_last_answer(self):
        self.assertEqual(json.loads(call(self.main, "GET", "/api/status", FRIEND)[1])["map"]["updated"], 1798090950)
        api = self.main._api

        def failing(method, url, timeout=15, **kw):
            if url == self.main.GCS_OBJECTS:
                raise self.main.ComputeError("HTTP 503")
            return api(method, url, timeout, **kw)
        self.main._api = failing
        self.main._map_index[0] = 0
        self.assertEqual(json.loads(call(self.main, "GET", "/api/status", FRIEND)[1])["map"]["updated"], 1798090950)


class FriendsWhoMaySwitch(PageBase):
    env = {"MAP_BUCKET": "mc-map-0a1b2c3d", "FRIENDS_CAN_SWITCH": "true"}

    def test_they_see_every_world(self):
        cookie = self.session(FRIEND)
        self.assertEqual(json.loads(call(self.main, "GET", "/map/settings.json", cookie=cookie)[1])["maps"],
                         ["world", "world_nether", "other"])
        self.assertEqual(call(self.main, "GET", "/map/maps/other/settings.json", cookie=cookie)[0], 200)


class MapNeverBreaksThePage(PageBase):
    def test_any_listing_failure_keeps_status_working(self):
        for boom in (RuntimeError("connection reset"), TimeoutError("timed out"), ValueError("not json"),
                     self.main.ComputeError("HTTP 503")):
            self.setUp()
            compute = self.compute

            def api(method, url, timeout=15, boom=boom, compute=compute, **kw):
                if url == self.main.GCS_OBJECTS:
                    self.lists.append(1)
                    raise boom
                return compute(method, url, timeout, **kw)
            self.main._api = api
            code, body, _ = call(self.main, "GET", "/api/status", FRIEND)
            self.assertEqual((code, json.loads(body)["map"]), (200, {"updated": None}), boom)
            call(self.main, "GET", "/api/status", FRIEND)
            self.assertEqual(len(self.lists), 1, boom)    # not retried on every poll

    def test_listing_is_not_done_under_the_lock(self):
        seen = []

        def api(method, url, timeout=15, **kw):
            if url == self.main.GCS_OBJECTS:
                seen.append(self.main._map_index_lock.locked())
                return {"items": []}
            return self.compute(method, url, timeout, **kw)
        self.main._api = api
        self.main.map_index()
        self.assertEqual(seen, [False])

    def test_any_read_failure_is_a_502_for_that_request_only(self):
        cookie = self.session()
        for boom in (RuntimeError("urllib3 broke: secret detail"), TimeoutError("secret detail"), OSError("secret detail")):
            def gcs_read(name, boom=boom):
                raise boom
            self.main.gcs_read = gcs_read
            code, body, h = call(self.main, "GET", "/map/maps/world/tiles/1/x0/z-1.png", cookie=cookie)
            self.assertEqual(code, 502, boom)
            self.assertNotIn("secret detail", body if isinstance(body, str) else body.decode())
            self.assertEqual(call(self.main, "GET", "/api/status", FRIEND)[0], 200)
        # ...and every slot was given back.
        self.assertTrue(all(self.main._map_reads.acquire(blocking=False) for _ in range(self.main.MAP_MAX_READS)))

    def test_tile_reads_are_capped_so_the_page_keeps_room_for_status(self):
        cookie = self.session()
        for _ in range(self.main.MAP_MAX_READS):
            self.assertTrue(self.main._map_reads.acquire(blocking=False))
        code, _, h = call(self.main, "GET", "/map/maps/world/tiles/1/x0/z-1.png", cookie=cookie)
        self.assertEqual((code, h["Retry-After"]), (503, "2"))
        self.assertEqual(self.reads, [])
        # What needs no bucket read is still served, and so is the start page.
        self.assertEqual(call(self.main, "GET", "/map/", cookie=cookie)[0], 200)
        self.assertEqual(call(self.main, "GET", "/map/maps/world/live/players.json", cookie=cookie)[0], 200)
        self.assertEqual(call(self.main, "GET", "/api/status", FRIEND)[0], 200)
        self.main._map_reads.release()
        self.assertEqual(call(self.main, "GET", "/map/maps/world/tiles/1/x0/z-1.png", cookie=cookie)[0], 200)
        # One map tab asks for at most 16 tiles at once (8 per tile manager, two managers), and
        # the page has slots left over beyond the cap.
        self.assertGreaterEqual(self.main.MAP_MAX_READS, 16)
        with open(os.path.join(ROOT, "map.tf")) as f:
            m = re.search(r"page_concurrency = var\.map_enabled \? (\d+) : 8", f.read())
        self.assertGreaterEqual(int(m.group(1)) - self.main.MAP_MAX_READS, 4)
        with open(os.path.join(ROOT, "page.tf")) as f:
            tf = f.read()
        self.assertIn("max_instance_request_concurrency = local.page_concurrency", tf)
        self.assertIn("THREADS = tostring(local.page_concurrency)", tf)


class ModeratorMap(PageBase):
    env = dict(PageBase.env, MODERATOR_EMAILS=MOD_EMAIL)

    def test_a_moderator_gets_the_current_worlds_map_like_a_friend(self):
        req = FakeRequest("POST", "/api/map/session", FRIEND, gtoken=id_token(email=MOD_EMAIL))
        out, code, headers = self.main.page(req)
        self.assertEqual(code, 200)
        cookie = headers["Set-Cookie"].split(";")[0].split("=", 1)[1]
        self.assertTrue(cookie.startswith("v1.f."))
        self.assertEqual(json.loads(call(self.main, "GET", "/map/settings.json", cookie=cookie)[1])["maps"],
                         ["world", "world_nether"])
        self.assertEqual(call(self.main, "GET", "/map/maps/other/settings.json", cookie=cookie)[0], 404)
        self.assertEqual([r for r in ("friend", "moderator", "owner") if self.main.may(r, "map")],
                         ["friend", "moderator", "owner"])
        self.assertEqual([r for r in ("friend", "moderator", "owner") if self.main.may(r, "map.all")], ["owner"])


class MapOff(PageBase):
    env = {"MAP_BUCKET": "", "FRIENDS_CAN_SWITCH": "false"}

    def test_everything_is_closed(self):
        self.assertIsNone(json.loads(call(self.main, "GET", "/api/status", OWNER)[1])["map"])
        self.assertEqual(call(self.main, "POST", "/api/map/session", OWNER)[0], 404)
        cookie = self.main.make_session("owner", "world")
        self.assertEqual(call(self.main, "GET", "/map/", cookie=cookie)[0], 404)
        self.assertEqual((self.reads, self.lists), ([], []))


class BothSidesAgree(unittest.TestCase):
    def test_what_the_vm_uploads_is_what_the_page_reads(self):
        a, main = load_agent(), load_main(MAP_BUCKET="mc-map-0a1b2c3d")
        served = {"maps/w1/settings.json": "maps/w1/settings.json",
                  "maps/w1_nether/textures.json": "maps/w1_nether/textures.json.gz",
                  "maps/w1_end/tiles/0/x-1/2/z3/4.prbm": "maps/w1_end/tiles/0/x-1/2/z3/4.prbm.gz",
                  "maps/w1/tiles/3/x0/z-9.png": "maps/w1/tiles/3/x0/z-9.png"}
        for url, obj in served.items():
            self.assertTrue(main.MAP_DATA_RE.fullmatch(url), url)
            self.assertTrue(a.MAP_FILE_RE.fullmatch(obj), obj)
        for bad in ("maps/w1/tiles/0/x1/z1.js", "maps/w1/index.html", "maps/w1_caves/settings.json",
                    "maps/config/../settings.json", "maps/w1/tiles/1/x1/z1.png\n"):
            self.assertFalse(main.MAP_DATA_RE.fullmatch(bad), bad)
            self.assertFalse(a.MAP_FILE_RE.fullmatch(bad), bad)
        self.assertIn("map", main.PHASES)
        self.assertEqual(a.TILE, main._TILE)


class Vendored(unittest.TestCase):
    MAP = os.path.join(ROOT, "functions", "map")

    def vendor(self):
        spec = importlib.util.spec_from_file_location("vendor_bluemap", os.path.join(ROOT, "scripts", "vendor-bluemap.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    def test_files_match_their_checksums(self):
        v = self.vendor()
        self.assertEqual(v.sums(self.MAP), v.read_sums(self.MAP))
        self.assertGreater(len(v.sums(self.MAP)), 30)

    def test_no_minecraft_skin_or_server_scripts(self):
        names = [os.path.join(r, n) for r, _, ns in os.walk(self.MAP) for n in ns]
        self.assertFalse([n for n in names if n.endswith(("steve.png", ".php", ".map", ".html")) and not n.endswith("map/index.html")])
        v = self.vendor()
        self.assertFalse(v.wanted("assets/steve.png"))
        self.assertFalse(v.wanted("sql.php"))
        self.assertFalse(v.wanted("../x.js"))
        self.assertFalse(v.wanted("assets/../../x.js"))

    def test_versions_agree(self):
        v = self.vendor()
        with open(os.path.join(self.MAP, "VERSION")) as f:
            self.assertEqual(f.read().strip(), v.VERSION)
        with open(os.path.join(ROOT, "variables.tf")) as f:
            tf = f.read()
        block = re.search(r'variable "bluemap_version" \{.*?\n\}', tf, re.S).group(0)
        self.assertIn(f'default     = "{v.VERSION}"', block)
        block = re.search(r'variable "bluemap_cli_sha256" \{.*?\n\}', tf, re.S).group(0)
        self.assertRegex(block, r'default\s+= "[0-9a-f]{64}"')
        with open(os.path.join(self.MAP, "CREDITS.md")) as f:
            credits = f.read()
        self.assertIn(v.ZIP_SHA256, credits)
        self.assertIn(f"v{v.VERSION}", credits)


class VmScripts(unittest.TestCase):
    def read(self, name):
        with open(os.path.join(ROOT, "scripts", name)) as f:
            return f.read()

    def test_map_update_is_time_boxed_before_poweroff(self):
        sh = self.read("autooff.sh")
        self.assertIn('timeout -k 20 "$MAP_LIMIT" /usr/bin/python3 -I "$MC_AGENT" map', sh)
        self.assertIn("MC_AGENT=${MC_AGENT:-/usr/local/sbin/mc-agent}", sh)
        fast = sh[sh.index("if map_step; then"):]
        self.assertLess(fast.index("map_step"), fast.index("poweroff_now"))
        # Only the clean-stop path waits for the map; the safety nets power off at once.
        self.assertEqual(sh.count("map_step"), 2)   # its definition and that one call
        self.assertIn("MAP_LIMIT=${MAP_LIMIT:-0}", sh)
        # The unit sets only MAP_LIMIT: the test-only overrides stay at their real paths on the VM.
        unit = self.read("startup.sh.tftpl")
        unit = unit[unit.index("mc-autooff.service"):unit.index("systemctl enable mc-autooff")]
        self.assertEqual(re.findall(r"^Environment=(\w+)", unit, re.M), ["MAP_LIMIT"])

    def test_startup_passes_the_limit_and_blocks_metadata_for_containers(self):
        tpl = self.read("startup.sh.tftpl")
        self.assertIn("Environment=MAP_LIMIT=${map_limit}", tpl)
        guard = tpl[tpl.index("%{ if map_enabled ~}"):tpl.index("%{ endif ~}")]
        self.assertIn('R="-p tcp -d 169.254.169.254 ! --dport 53 -j REJECT"', guard)
        self.assertIn("iptables -w 10 -I DOCKER-USER $R", guard)
        # Fails closed: verified, and no container is started without it...
        self.assertIn("iptables -w 10 -C DOCKER-USER $R\nMC_GUARD_SCRIPT", guard)
        self.assertRegex(guard, r"if ! /usr/local/sbin/mc-metadata-guard; then\n  echo [^\n]+\n  exit 1\nfi")
        self.assertNotIn("WARNING", guard)
        self.assertLess(tpl.index("%{ endif ~}"), tpl.index("up -d"))
        self.assertLess(tpl.index("%{ endif ~}"), tpl.index("compose.yml\" pull"))
        # ...and on later boots Docker itself waits for the rule.
        self.assertIn("Before=docker.service", guard)
        self.assertIn("[Unit]\nRequires=mc-metadata-guard.service\nAfter=mc-metadata-guard.service", guard)
        self.assertIn("systemctl enable mc-metadata-guard", guard)
        # The agent checks the very same rule before a render.
        a = load_agent()
        self.assertEqual(" ".join(a.GUARD_RULE), "-p tcp -d 169.254.169.254 ! --dport 53 -j REJECT")
        with open(os.path.join(ROOT, "vm.tf")) as f:
            vm = f.read()
        self.assertIn("map_limit      = var.map_enabled ? var.map_render_minutes * 60 : 0", vm)
        self.assertIn("map_enabled    = var.map_enabled", vm)
        self.assertIn('scopes = ["https://www.googleapis.com/auth/devstorage.read_write"]', vm)

    def test_render_uses_its_own_pinned_java_25_not_the_minecraft_image(self):
        with open(os.path.join(ROOT, "variables.tf")) as f:
            tf = f.read()
        block = tf[tf.index('variable "map_java_image"'):tf.index('variable "map_max_gb"')]
        image = re.search(r'default = "([^"]+)"', block).group(1)
        self.assertRegex(image, r"^eclipse-temurin:25-jre@sha256:[0-9a-f]{64}$")
        a = load_agent()
        self.assertTrue(a.IMAGE_RE.fullmatch(image))
        self.assertIn("validation {", block)
        with open(os.path.join(ROOT, "map.tf")) as f:
            m = f.read()
        self.assertIn("image      = var.map_java_image", m)
        self.assertNotIn("mc_image", m)
        # With every default, the agent accepts what terraform writes.
        meta = {"enabled": True, "bucket": "mc-map-0a1b2c3d", "minutes": 10, "max_gb": 5, "version": "5.31",
                "sha256": re.search(r'variable "bluemap_cli_sha256".*?default\s*= "([0-9a-f]{64})"', tf, re.S).group(1),
                "image": image, "mc_version": "1.20.1"}
        self.assertEqual(a.parse_map(json.dumps(meta))["image"], image)
        for key in ("enabled", "bucket", "minutes", "max_gb", "version", "sha256", "image", "mc_version"):
            self.assertRegex(m, r"\n    %s\s+= " % key)

    def test_only_the_three_functions_that_change_the_vm_may_act_as_its_account(self):
        with open(os.path.join(ROOT, "map.tf")) as f:
            tf = f.read()
        grant = tf[tf.index('resource "google_service_account_iam_member" "acts_as_vm"'):]
        grant = grant[:grant.index("\n}\n")]
        self.assertEqual(re.findall(r"^\s+(\w+)\s+= google_service_account\.(\w+)\.email$", grant, re.M),
                         [("page", "page"), ("backup", "backup"), ("budget", "budget")])
        self.assertIn("for_each = var.map_enabled ? {", grant)
        # On the VM's own account only, never the project.
        self.assertIn("service_account_id = google_service_account.vm[0].name", grant)
        self.assertIn('role               = "roles/iam.serviceAccountUser"', grant)
        self.assertEqual(len(re.findall(r'resource "google_service_account_iam_member"', tf)), 1)
        for name in sorted(n for n in os.listdir(ROOT) if n.endswith(".tf")):
            with open(os.path.join(ROOT, name)) as f:
                src = f.read()
            self.assertNotRegex(src, r'google_project_iam_member"[^}]*serviceAccountUser', name)
            self.assertNotIn("serviceAccountTokenCreator", src, name)
        # Each of them really does change the VM.
        for name, perm in (("page.tf", "compute.instances.setMetadata"), ("backup.tf", "compute.instances.attachDisk"),
                           ("budget.tf", "compute.instances.stop")):
            with open(os.path.join(ROOT, name)) as f:
                self.assertIn(perm, f.read())

    def test_bucket_is_private_and_narrowly_shared(self):
        with open(os.path.join(ROOT, "map.tf")) as f:
            tf = f.read()
        self.assertIn('public_access_prevention    = "enforced"', tf)
        self.assertIn("uniform_bucket_level_access = true", tf)
        self.assertNotIn("allUsers", tf)
        self.assertNotIn("allAuthenticatedUsers", tf)
        self.assertEqual(tf.count('resource "google_storage_bucket_iam_member"'), 2)
        self.assertNotIn("google_project_iam_member", tf)   # no project-wide grant for the VM
        self.assertIn("role   = google_project_iam_custom_role.map_write.id", tf)


STUB_DOCKER = """#!/bin/bash
# docker, as mc-autooff uses it. State comes from files next to this script.
here=$(dirname "$0")
echo "docker $*" >> "$here/calls"
[ -e "$here/docker-dead" ] && exit 1
case "$1" in
  inspect)
    read -r status code < "$here/state"
    case "$3" in *ExitCode*) echo "$status $code" ;; *) echo "$status" ;; esac ;;
  logs) cat "$here/logs" 2>/dev/null ;;
  exec) exit 1 ;;
esac
exit 0
"""
STUB_TIMEOUT = """#!/usr/bin/env python3
# timeout [-k N] SECONDS command...: the part of coreutils' timeout that mc-autooff uses.
import subprocess, sys
args = sys.argv[1:]
if args[0] == "-k":
    args = args[2:]
try:
    sys.exit(subprocess.run(args[1:], timeout=float(args[0])).returncode)
except subprocess.TimeoutExpired:
    sys.exit(124)
"""
STUB_SYSTEMCTL = """#!/bin/bash
echo "systemctl $*" >> "$(dirname "$0")/calls"
"""
STUB_AGENT = """import os, sys, time
here = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(here, "calls"), "a") as f:
    f.write("agent " + " ".join(sys.argv[1:]) + "\\n")
mode = open(os.path.join(here, "agent-mode")).read().strip()
if mode == "hang":
    time.sleep(600)
if mode == "server-returns":      # mc-agent switched worlds during the render
    with open(os.path.join(here, "state"), "w") as f:
        f.write("running 0\\n")
if mode == "docker-dies":
    open(os.path.join(here, "docker-dead"), "w").close()
if mode == "crash":
    sys.exit(3)
"""


@unittest.skipUnless(shutil.which("bash"), "needs bash")
class AutoOffBehaviour(unittest.TestCase):
    """scripts/autooff.sh itself, with docker, timeout, systemctl and the agent replaced by stubs."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = t = self.tmp.name
        for name, body in (("docker", STUB_DOCKER), ("timeout", STUB_TIMEOUT), ("systemctl", STUB_SYSTEMCTL)):
            with open(os.path.join(t, name), "w") as f:
                f.write(body)
            os.chmod(os.path.join(t, name), 0o755)
        with open(os.path.join(t, "agent.py"), "w") as f:
            f.write(STUB_AGENT)
        self.write("state", "exited 0")
        self.write("agent-mode", "ok")
        self.write("calls", "")
        open(os.path.join(t, "armed"), "w").close()
        self.proc = None

    def tearDown(self):
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
            self.proc.communicate()
        self.tmp.cleanup()

    def write(self, name, text):
        with open(os.path.join(self.dir, name), "w") as f:
            f.write(text + "\n" if text else "")

    def calls(self):
        with open(os.path.join(self.dir, "calls")) as f:
            return f.read().splitlines()

    def start(self, **env):
        t = self.dir
        full = {"PATH": t + os.pathsep + os.environ["PATH"], "POLL": "0.1", "IDLE_GRACE": "0", "DOWN_LIMIT": "100000",
                "ARMED": t + "/armed", "HOLD": t + "/hold", "BUSY": t + "/busy", "MAP_BUSY": t + "/mc-map.busy",
                "MC_AGENT": t + "/agent.py", "MAP_LIMIT": "30"}
        full.update(env)
        self.proc = subprocess.Popen(["bash", os.path.join(ROOT, "scripts", "autooff.sh")], env=full,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def finish(self, seconds=20):
        out, _ = self.proc.communicate(timeout=seconds)
        return out

    def test_clean_stop_updates_the_map_then_powers_off(self):
        open(os.path.join(self.dir, "mc-map.busy"), "w").close()
        self.start()
        out = self.finish()
        calls = self.calls()
        self.assertIn("agent map", calls)
        self.assertEqual(calls[-1], "systemctl poweroff")
        self.assertLess(calls.index("agent map"), calls.index("systemctl poweroff"))
        self.assertIn("docker rm -f mc-map", calls)                         # nothing is left rendering
        self.assertFalse(os.path.exists(os.path.join(self.dir, "mc-map.busy")))
        self.assertIn("updating the map (at most 30s)", out)

    def test_a_render_that_hangs_is_cut_off_and_the_vm_still_powers_off(self):
        self.write("agent-mode", "hang")
        began = time.time()
        self.start(MAP_LIMIT="1")
        out = self.finish()
        self.assertLess(time.time() - began, 15)
        self.assertIn("map update ended early (status 124)", out)
        self.assertEqual(self.calls()[-1], "systemctl poweroff")

    def test_a_failed_map_step_still_powers_off(self):
        self.write("agent-mode", "crash")
        self.start()
        self.assertIn("map update ended early (status 3)", self.finish())
        self.assertEqual(self.calls()[-1], "systemctl poweroff")

    def test_docker_not_answering_after_the_map_still_powers_off(self):
        self.write("agent-mode", "docker-dies")
        self.start()
        self.finish()
        self.assertEqual(self.calls()[-1], "systemctl poweroff")

    def test_server_back_during_the_render_means_no_poweroff(self):
        self.write("agent-mode", "server-returns")
        self.start()
        deadline = time.time() + 15
        # Wait for the map step, then for a few more polls with the server running.
        while time.time() < deadline and not any(c.startswith("docker exec mc") for c in self.calls()):
            time.sleep(0.1)
        time.sleep(0.5)
        self.assertIsNone(self.proc.poll())                # still watching
        self.assertNotIn("systemctl poweroff", self.calls())
        self.assertEqual(self.calls().count("agent map"), 1)
        self.proc.kill()
        self.assertIn("server is running again: not powering off", self.proc.communicate()[0])

    def test_map_off_powers_off_without_the_agent(self):
        self.start(MAP_LIMIT="0")
        self.finish()
        self.assertEqual(self.calls()[-1], "systemctl poweroff")
        self.assertNotIn("agent map", self.calls())

    def test_a_crashed_server_gets_no_map_step_only_the_safety_net(self):
        self.write("state", "exited 1")
        self.start(DOWN_LIMIT="1")
        out = self.finish()
        self.assertNotIn("agent map", self.calls())
        self.assertEqual(self.calls()[-1], "systemctl poweroff")
        self.assertIn("server not running for", out)

    def test_not_armed_means_no_map_step(self):
        os.remove(os.path.join(self.dir, "armed"))
        self.start(DOWN_LIMIT="1")
        self.finish()
        self.assertNotIn("agent map", self.calls())
        self.assertEqual(self.calls()[-1], "systemctl poweroff")


if __name__ == "__main__":
    unittest.main()
