"""The error pages: every answer a browser may be looking at that isn't the page itself (404, 405,
500) is one fixed, themed page with the page's own headers. The API keeps its JSON errors."""
import json
import os
import re
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET

from helpers import FRIEND, FakeRequest, load_main

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "make-error-art.py")
HEADERS = {
    "Cache-Control": "private, no-store",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Content-Type": "text/html; charset=utf-8",
}


def static(name):
    with open(os.path.join(ROOT, "functions", "static", name), "rb") as f:
        return f.read()


class Pages(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.main = load_main()

    def pages(self):
        return {404: self.main.NOT_FOUND_PAGE, 405: self.main.WRONG_METHOD_PAGE, 500: self.main.SERVER_ERROR_PAGE}

    def check_headers(self, headers, extra=()):
        self.assertEqual(headers, {**HEADERS, "Content-Security-Policy": self.main.CSP, **dict(extra)})

    def test_unknown_addresses(self):
        for method, path in (("GET", "/foo"), ("GET", "/foo/bar.html"), ("POST", "/foo"), ("GET", "/static/nope.js"),
                             ("GET", "/static/../main.py"), ("GET", "/index.html"), ("DELETE", "/nope"), ("GET", "/signin"),
                             ("GET", "/apiary"), ("GET", "/privacy/more")):
            body, code, headers = self.main.page(FakeRequest(method, path))
            self.assertEqual((code, body), (404, self.main.NOT_FOUND_PAGE), (method, path))
            self.check_headers(headers)

    def test_wrong_method_on_a_public_address(self):
        for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS"):
            for path in ("/", "/privacy", "/privacy/", "/static/app.css", "/static/favicon.svg"):
                body, code, headers = self.main.page(FakeRequest(method, path))
                self.assertEqual((code, body), (405, self.main.WRONG_METHOD_PAGE), (method, path))
                self.check_headers(headers, {"Allow": "GET, HEAD"})

    def test_head_is_answered_like_get(self):
        version = self.main.STATIC_VERSIONS["/static/app.css"]
        for path, args in (("/", None), ("/privacy", None), ("/privacy/", None), ("/static/favicon.svg", None),
                           ("/static/app.css", {"v": version}), ("/static/app.css", {"v": "0" * 10})):
            got = self.main.page(FakeRequest("GET", path, args=args))
            head = self.main.page(FakeRequest("HEAD", path, args=args))
            self.assertEqual(head, got, path)          # same status, same headers (caching included)
            self.assertEqual(got[1], 200, path)
            self.assertNotIn("Allow", head[2])
        # Everywhere else HEAD gets what any other method gets: nothing new answers to it.
        body, code, _ = self.main.page(FakeRequest("HEAD", "/foo"))
        self.assertEqual((code, body), (404, self.main.NOT_FOUND_PAGE))
        body, code, _ = self.main.page(FakeRequest("HEAD", "/signin"))
        self.assertEqual((code, body), (404, self.main.NOT_FOUND_PAGE))
        for path in ("/api/status", "/api/logs", "/api/start"):
            body, code, headers = self.main.page(FakeRequest("HEAD", path, FRIEND))
            self.assertEqual((code, json.loads(body)), (404, {"error": "Not found."}), path)

    def test_a_wrong_method_elsewhere_stays_the_plain_404(self):
        # The API and the sign-in callback: a 405 there would say which addresses exist.
        for method, path in (("POST", "/api/status"), ("GET", "/api/start"), ("PUT", "/api/logs")):
            body, code, headers = self.main.page(FakeRequest(method, path, FRIEND))
            self.assertEqual((code, json.loads(body)), (404, {"error": "Not found."}), (method, path))
            self.assertEqual(headers["Content-Type"], "application/json")
            self.assertNotIn("Allow", headers)
        for method in ("GET", "PUT", "DELETE"):
            body, code, headers = self.main.page(FakeRequest(method, "/signin"))
            self.assertEqual((code, body), (404, self.main.NOT_FOUND_PAGE))
            self.assertNotIn("Allow", headers)

    def test_the_api_keeps_json(self):
        body, code, headers = self.main.page(FakeRequest("GET", "/api/nope"))
        self.assertEqual((code, json.loads(body), headers["Content-Type"]), (404, {"error": "Not found."}, "application/json"))
        body, code, headers = self.main.page(FakeRequest("GET", "/api/status", "wrong-key"))
        self.assertEqual((code, json.loads(body), headers["Content-Type"]), (404, {"error": "Not found."}, "application/json"))

    def test_a_failure_says_nothing_about_itself(self):
        main = load_main()
        secret = "hunter2-/srv/minecraft-Traceback"

        def boom(request):
            raise RuntimeError(secret)
        main._page = boom
        main.traceback.print_exc = lambda: None
        for method, path in (("GET", "/"), ("GET", "/foo"), ("POST", "/signin"), ("GET", "/privacy")):
            body, code, headers = main.page(FakeRequest(method, path, "some-key"))
            self.assertEqual((code, body), (500, main.SERVER_ERROR_PAGE), path)
            self.assertEqual(headers, {**HEADERS, "Content-Security-Policy": main.CSP})
        body, code, headers = main.page(FakeRequest("GET", "/api/status", "some-key"))
        self.assertEqual((code, headers["Content-Type"]), (500, "application/json"))
        self.assertEqual(list(json.loads(body)), ["error"])
        for out in (body.encode(), main.SERVER_ERROR_PAGE):
            for word in (b"hunter2", b"srv", b"Traceback", b"RuntimeError", b"some-key", b".py"):
                self.assertNotIn(word, out)

    def test_nothing_from_the_request_is_in_the_answer(self):
        marker = "zq9marker"
        req = FakeRequest("GET", f"/{marker}", marker, args={"x": marker}, cookies={"__session": marker},
                          headers={"User-Agent": marker, "Referer": f"https://{marker}.example/"})
        body, code, _ = self.main.page(req)
        self.assertEqual((code, body), (404, self.main.NOT_FOUND_PAGE))
        body, code, _ = self.main.page(FakeRequest("POST", "/", marker, args={"x": marker}))
        self.assertEqual((code, body), (405, self.main.WRONG_METHOD_PAGE))
        for page in self.pages().values():
            self.assertNotIn(marker.encode(), page)

    def test_each_page_is_static_strict_and_has_the_way_back(self):
        for code, page in self.pages().items():
            html = page.decode()
            self.assertTrue(html.startswith("<!doctype html>"))
            for banned in ("<script", "<style", " style=", "<iframe", "<form", "http://", "https://", "javascript:", " on", "#k=", "?k=", "key"):
                self.assertNotIn(banned, html.lower(), (code, banned))
            self.assertIn(f'<p class="code">{code}</p>', html)
            self.assertIn('<meta name="robots" content="noindex,nofollow">', html)
            self.assertIn('<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">', html)
            self.assertEqual(re.findall(r'<a [^>]*>([^<]*)</a>', html), ["BACK TO THE PAGE"])
            self.assertIn('<a class="btn" href="/">BACK TO THE PAGE</a>', html)   # the bare address: no key, no query
            self.assertEqual(html.count("<h1>"), 1)
            self.assertIn('alt=""', html)                                         # the dog is decoration
        self.assertEqual(len(set(self.pages().values())), 3)

    def test_assets_are_versioned_and_served(self):
        for page in self.pages().values():
            refs = re.findall(r'(?:href|src)="(/static/[^"?]+)(?:\?v=([0-9a-f]{10}))?"', page.decode())
            self.assertEqual({p for p, _ in refs}, {"/static/error.css", "/static/dog-puzzled.svg", "/static/favicon.svg", "/static/favicon-32.png"})
            for path, version in refs:
                self.assertEqual(version, self.main.STATIC_VERSIONS[path], path)
                _, code, headers = self.main.page(FakeRequest("GET", path, args={"v": version}))
                self.assertEqual((code, headers["Cache-Control"]), (200, "public, max-age=31536000, immutable"), path)
        css = self.main.STATIC["/static/error.css"][0].decode()
        for path in ("/static/ps2p.ttf", "/static/textures/oak_planks.png"):
            self.assertIn(f"{path}?v={self.main.STATIC_VERSIONS[path]}", css)

    def test_stylesheet_stays_inside_the_csp(self):
        css = static("error.css").decode()
        self.assertEqual(set(re.findall(r"url\(([^)]*)\)", css)), {"/static/ps2p.ttf", "/static/textures/oak_planks.png"})
        self.assertNotRegex(css, r"@import|https?:|expression\(")
        self.assertIn(".btn:focus-visible", css)


class Art(unittest.TestCase):
    def test_committed_file_matches_the_generator(self):
        r = subprocess.run([sys.executable, SCRIPT, "--check"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_the_dog_is_inert_and_in_the_dogs_own_colours(self):
        text = static("dog-puzzled.svg").decode()
        root = ET.fromstring(text)
        self.assertEqual({el.tag.split("}")[-1] for el in root.iter()}, {"svg", "rect"})
        self.assertLessEqual({a for el in root.iter() for a in el.attrib}, {"viewBox", "shape-rendering", "x", "y", "width", "height", "fill"})
        self.assertNotRegex(text.lower(), r"<script|javascript:|url\(|@import|<style|href")
        with open(os.path.join(ROOT, "functions", "static", "character.js")) as f:
            palette = set(re.findall(r"#[0-9a-f]{6}", re.search(r"const DOGC = \{([^}]*)\}", f.read()).group(1)))
        self.assertLessEqual({el.attrib["fill"] for el in root.iter() if "fill" in el.attrib}, palette)


if __name__ == "__main__":
    unittest.main()
