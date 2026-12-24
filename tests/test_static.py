"""Static assets: the generated icons, how they're served, the tab title, the dog."""

import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zlib

from helpers import FakeRequest, ROOT, load_main

STATIC = os.path.join(ROOT, "functions", "static")
ICONS = ("favicon.svg", "favicon-online.svg", "favicon-32.png", "apple-touch-icon.png")


def read(name):
    with open(os.path.join(STATIC, name), "rb") as f:
        return f.read()


def png_info(data):
    """(width, height, colour type, rows of raw RGBA bytes) for our unfiltered 8-bit RGBA PNGs."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, ihdr = 8, b"", None
    while pos < len(data):
        (n,) = struct.unpack(">I", data[pos:pos + 4])
        kind, body = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + n]
        if kind == b"IHDR":
            ihdr = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            idat += body
        pos += 12 + n
    w, h, depth, ctype = ihdr[:4]
    raw = zlib.decompress(idat)
    stride = 1 + w * 4
    return w, h, ctype, [raw[y * stride + 1:(y + 1) * stride] for y in range(h)]


class Icons(unittest.TestCase):
    def test_files_match_the_generator(self):
        spec = importlib.util.spec_from_file_location("make_favicon", os.path.join(ROOT, "scripts", "make-favicon.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        tmp = tempfile.mkdtemp()
        try:
            mod.build(tmp)
            for name in ICONS:
                with open(os.path.join(tmp, name), "rb") as f:
                    self.assertEqual(f.read(), read(name), f"{name} differs: re-run scripts/make-favicon.py")
        finally:
            shutil.rmtree(tmp)

    def test_png_sizes_and_opaque_touch_icon(self):
        w, h, ctype, _ = png_info(read("favicon-32.png"))
        self.assertEqual((w, h, ctype), (32, 32, 6))
        w, h, ctype, rows = png_info(read("apple-touch-icon.png"))
        self.assertEqual((w, h), (180, 180))
        self.assertTrue(all(row[i] == 255 for row in rows for i in range(3, len(row), 4)),
                        "the touch icon must be opaque (iOS shows transparency as black)")

    def test_svgs_are_inert(self):
        for name in ("favicon.svg", "favicon-online.svg"):
            text = read(name).decode()
            root = ET.fromstring(text)
            tags = {el.tag.split("}")[-1] for el in root.iter()}
            self.assertLessEqual(tags, {"svg", "rect", "circle"}, name)
            attrs = {a for el in root.iter() for a in el.attrib}
            self.assertFalse({a for a in attrs if a.lower().startswith("on") or "href" in a or a == "style"}, name)
            self.assertNotRegex(text.lower(), r"<script|javascript:|url\(|@import|<style")


class Serving(unittest.TestCase):
    def setUp(self):
        self.main = load_main()

    def get(self, path):
        body, code, headers = self.main.page(FakeRequest("GET", path))
        return code, body, headers

    def test_icons_served_with_types_and_csp(self):
        for name, ctype in (("favicon.svg", "image/svg+xml"), ("favicon-online.svg", "image/svg+xml"),
                            ("favicon-32.png", "image/png"), ("apple-touch-icon.png", "image/png"),
                            ("title.js", "text/javascript; charset=utf-8")):
            code, body, h = self.get("/static/" + name)
            self.assertEqual((code, h["Content-Type"]), (200, ctype), name)
            self.assertIn("default-src 'none'", h["Content-Security-Policy"])
            self.assertEqual(h["X-Content-Type-Options"], "nosniff")

    def test_index_links_icons_and_title_script(self):
        html = read("index.html").decode()
        for ref in ('href="/static/favicon.svg"', 'href="/static/favicon-32.png"',
                    'rel="apple-touch-icon" href="/static/apple-touch-icon.png"', 'src="/static/title.js"'):
            self.assertIn(ref, html)
        self.assertNotIn("data:,", html)
        self.assertLess(html.index("/static/title.js"), html.index("/static/app.js"))


@unittest.skipUnless(shutil.which("node"), "node is not installed")
class TabTitle(unittest.TestCase):
    CASES = [
        ({"status": "RUNNING", "ready": True, "online": 2, "max": 10, "world": "survival", "role": "friend",
          "players": [{"name": "SecretPlayer"}]}, "Survival \u00b7 Online 2/10", True),
        ({"status": "RUNNING", "ready": True, "online": None, "max": None, "world": "survival", "role": "friend"},
         "Survival \u00b7 Online", True),
        ({"status": "STAGING", "world": "survival", "role": "owner"}, "Survival \u00b7 Starting\u2026 \u00b7 Owner", False),
        ({"status": "RUNNING", "ready": False, "world": "survival"}, "Survival \u00b7 Starting\u2026", False),
        ({"status": "TERMINATED", "world": "survival"}, "Survival \u00b7 Asleep", False),
        ({"status": "TERMINATED", "budget_locked": True, "world": "survival"}, "Survival \u00b7 Resting", False),
        ({"status": "STOPPING", "world": "survival"}, "Survival \u00b7 Saving\u2026", False),
        ({"status": "RUNNING", "ready": True, "world": "two", "running_world": "survival",
          "phase": {"name": "warn", "seconds": 20}}, "Survival \u00b7 Switching soon", False),
        ({"status": "RUNNING", "ready": True, "world": "two", "running_world": "survival"},
         "Survival \u00b7 Switching\u2026", False),
        (None, "Minecraft server", False),
    ]

    def test_titles(self):
        script = """
const vm = require("vm"), fs = require("fs");
const ctx = {}; vm.createContext(ctx);
vm.runInContext(fs.readFileSync(process.argv[1], "utf8"), ctx);
const cases = JSON.parse(process.argv[2]);
console.log(JSON.stringify(cases.map((c) => [vm.runInContext("tabTitle", ctx)(c), vm.runInContext("tabOnline", ctx)(c)])));
"""
        cases = [c[0] for c in self.CASES]
        out = subprocess.run(["node", "-e", script, os.path.join(STATIC, "title.js"), json.dumps(cases)],
                             capture_output=True, text=True, check=True, timeout=30).stdout
        for (st, title, online), (got, got_online) in zip(self.CASES, json.loads(out)):
            self.assertEqual((got, got_online), (title, online), st)
            self.assertNotIn("SecretPlayer", got)


class Dog(unittest.TestCase):
    def test_tapping_the_dog_leaves_the_scene_alone(self):
        js = read("scene.js").decode()
        body = re.search(r"function egg\(\) \{(.*?)\n\}", js, re.S).group(1)
        for forbidden in ("applyScene", "buildWorld", "S.loc", "S.tod", "eggUntil", "Golden"):
            self.assertNotIn(forbidden, body)
        self.assertIn("hearts.push", body)
        self.assertIn("function sceneKind() { return S.loc; }", js)
        self.assertNotIn("eggUntil", js)


if __name__ == "__main__":
    unittest.main()
