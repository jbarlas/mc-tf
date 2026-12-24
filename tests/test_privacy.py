"""The privacy note at /privacy: public (no page key), static, the page's own headers, built from PRIVACY.md."""

import importlib.util
import os
import re
import subprocess
import sys
import unittest

from helpers import ROOT, FakeRequest, load_main

SCRIPT = os.path.join(ROOT, "scripts", "make-privacy.py")


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def generator():
    spec = importlib.util.spec_from_file_location("make_privacy", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Route(unittest.TestCase):
    def setUp(self):
        self.main = load_main()

    def get(self, path="/privacy", **kw):
        return self.main.page(FakeRequest("GET", path, **kw))

    def test_public_without_a_key(self):
        body, code, headers = self.get()
        self.assertEqual(code, 200)
        self.assertEqual(headers["Content-Type"], "text/html; charset=utf-8")
        self.assertIn(b"<h1>Privacy</h1>", body)
        self.assertEqual(self.get("/privacy/")[1], 200)

    def test_same_headers_as_the_page(self):
        _, _, headers = self.get()
        for k, v in self.main.INDEX_HEADERS.items():
            self.assertEqual(headers[k], v, k)
        self.assertEqual(headers["Content-Security-Policy"], self.main.CSP)
        self.assertEqual(headers["Cache-Control"], "private, no-store")
        self.assertEqual(headers["X-Robots-Tag"], "noindex")

    def test_the_same_for_everyone(self):
        anon = self.get()[0]
        self.assertEqual(self.get(key="friend-token")[0], anon)
        self.assertEqual(self.get(host="milkbucket.web.app")[0], anon)
        self.assertEqual(self.get(headers={"X-Forwarded-Host": "milkbucket.web.app"})[0], anon)
        self.assertEqual(self.get(cookies={"__session": "s.x"})[0], anon)

    def test_only_get(self):
        body, code, headers = self.main.page(FakeRequest("POST", "/privacy"))
        self.assertEqual((code, headers["Allow"], body), (405, "GET, HEAD", self.main.WRONG_METHOD_PAGE))

    def test_static_and_strict(self):
        html = self.get()[0].decode()
        for banned in ("<script", " style=", "<iframe", "<form", "http://", "https://"):
            self.assertNotIn(banned, html, banned)
        self.assertIn('<meta name="robots" content="noindex">', html)
        css = re.search(r'href="(/static/privacy\.css)\?v=([0-9a-f]{10})"', html)
        self.assertIsNotNone(css)                                     # versioned like every other asset
        self.assertEqual(css.group(2), self.main.STATIC_VERSIONS["/static/privacy.css"])
        _, code, headers = self.get(css.group(1), args={"v": css.group(2)})
        self.assertEqual((code, headers["Content-Type"]), (200, "text/css; charset=utf-8"))


class Built(unittest.TestCase):
    def test_up_to_date(self):
        r = subprocess.run([sys.executable, SCRIPT, "--check"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_every_part_of_the_note_is_there(self):
        page = read("functions", "privacy.html")
        md = read("PRIVACY.md")
        for heading in re.findall(r"^#+ (.+)$", md, re.M):
            self.assertIn(">" + heading + "</h", page)
        self.assertEqual(page.count("<li>"), len(re.findall(r"^- ", md, re.M)))
        self.assertIn("<code>__session</code>", page)
        self.assertIn("<b>Cookie:</b>", page)

    def test_nothing_in_the_note_becomes_markup(self):
        out = generator().body("# A <b>\n\nText with <script>alert(1)</script> & **bold** `x<y`\n\n- one <i>\n")
        self.assertNotIn("<script>", out)
        self.assertIn("&lt;script&gt;", out)
        self.assertIn("<b>bold</b>", out)
        self.assertIn("<code>x&lt;y</code>", out)
        self.assertIn("<li>one &lt;i&gt;</li>", out)


class Footer(unittest.TestCase):
    def test_small_link_in_the_footer(self):
        html, css = read("functions", "static", "index.html"), read("functions", "static", "app.css")
        self.assertIn('<a class="corner privacy" href="/privacy" target="_blank" rel="noopener noreferrer">Privacy</a>', html)
        rule = re.search(r"\.corner\.privacy \{([^}]*)\}", css).group(1)
        self.assertIn("pointer-events: auto", rule)              # the corners otherwise let taps through
        self.assertIn("font-size: 7px", rule)


if __name__ == "__main__":
    unittest.main()
