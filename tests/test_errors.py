"""The error pages: every answer a browser may be looking at that isn't the page itself (404, 405,
500) is one fixed, themed page with the page's own headers. The API keeps its JSON errors."""
import json
import os
import re
import hashlib
import struct
import unittest

from helpers import FRIEND, FakeRequest, load_main

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "scripts", "make-error-dog.mjs")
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
            self.assertEqual(re.findall(r"<script[^>]*>[^<]*</script>", html), [f'<script src="/static/error.js?v={self.main.STATIC_VERSIONS["/static/error.js"]}" defer></script>'])
            self.assertEqual(html.count("<script"), 1)                              # that one file, nothing inline
            for banned in ("<style", " style=", "<iframe", "<form", "http://", "https://", "javascript:", " on", "#k=", "?k=", "key"):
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
            self.assertEqual({p for p, _ in refs}, {"/static/error.css", "/static/error.js", "/static/dogs/beagle.png", "/static/favicon.svg", "/static/favicon-32.png"})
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
    """The dog on the error pages is the scene's own, drawn by character.js's code (scripts/make-error-dog.mjs)."""

    def breeds(self):
        with open(os.path.join(ROOT, "functions", "static", "character.js"), encoding="utf-8") as f:
            block = re.search(r"^const DOG_BREEDS = \{\n([\s\S]*?)^\};", f.read(), re.M).group(1)
        return set(re.findall(r"^  (\w+): +\{", block, re.M))

    def test_one_picture_for_every_breed_in_the_scene_settings(self):
        breeds = self.breeds()
        self.assertIn("beagle", breeds)
        self.assertGreaterEqual(len(breeds), 9)
        folder = os.path.join(ROOT, "functions", "static", "dogs")
        self.assertEqual({f[:-4] for f in os.listdir(folder)}, breeds)      # a new breed: run the script again
        main = load_main()
        self.assertEqual(set(main.ERROR_DOGS.values()), breeds)
        listed = dict(pair.split("=") for pair in re.search(r'data-dogs="([^"]*)"', main.NOT_FOUND_PAGE.decode()).group(1).split(" "))
        self.assertEqual(listed, {b: main.STATIC_VERSIONS[f"/static/dogs/{b}.png"] for b in breeds})
        for b in breeds:
            _, code, headers = main.page(FakeRequest("GET", f"/static/dogs/{b}.png", args={"v": listed[b]}))
            self.assertEqual((code, headers["Content-Type"], headers["Cache-Control"]), (200, "image/png", "public, max-age=31536000, immutable"))

    def test_the_pictures_are_pngs_of_one_size_shown_at_twice_that(self):
        sizes = set()
        for b in self.breeds():
            png = static(f"dogs/{b}.png")
            self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
            w, h, depth, ctype = struct.unpack(">IIBB", png[16:26])
            self.assertEqual((depth, ctype), (8, 6))                      # RGBA: the sky shows through around it
            self.assertLess(len(png), 20000)
            sizes.add((w, h))
        self.assertEqual(len(sizes), 1)                                   # swapping one for another moves nothing
        (w, h), = sizes
        main = load_main()
        self.assertEqual(main.DOG_SIZE, (w * 2, h * 2))
        self.assertIn(f'width="{w * 2}" height="{h * 2}"'.encode(), main.NOT_FOUND_PAGE)
        self.assertIn(f"width: {w * 2}px; height: {h * 2}px;", static("error.css").decode())
        self.assertIn("image-rendering: pixelated", static("error.css").decode())   # enlarged with hard edges, as the scene looks

    def test_the_script_only_swaps_to_a_listed_picture(self):
        js = static("error.js").decode()
        self.assertEqual(js.count('localStorage.getItem("mc-scene")'), 1)           # the Scene settings, as app.js saves them
        self.assertIn('localStorage.setItem("mc-scene"', static("app.js").decode())
        self.assertIn("breed: S.breed", static("app.js").decode())
        for banned in ("innerHTML", "eval(", "Function(", "fetch(", "XMLHttpRequest", "setItem", "document.write", "location", "http", "cookie"):
            self.assertNotIn(banned, js, banned)
        self.assertEqual(re.findall(r"\.src = (.*);", js), ['"/static/dogs/" + breed + ".png?v=" + version'])   # the one thing it changes
        self.assertIn('/^[a-z]{1,24}$/.test(breed)', js)
        self.assertIn('/^[0-9a-f]{10}$/.test(version)', js)
        self.assertIn("known.get(breed)", js)                                       # a Map: no inherited names

    def test_it_was_drawn_from_the_scene_dogs_current_code(self):
        # The same pieces of character.js the script cuts out, and the state it draws; the picture
        # records their hash. A change to the scene dog fails here until the script is run again.
        with open(os.path.join(ROOT, "functions", "static", "character.js"), encoding="utf-8") as f:
            text = f.read()
        with open(SCRIPT, encoding="utf-8") as f:
            script = f.read()
        cuts = [r"^const clamp = .*\n", r"^function boxFaces\([\s\S]*?^\}\n", r"^function darkCopy\([\s\S]*?^\}\n",
                r"^function drawBoxes\([\s\S]*?^\}\n", r"^const DOGC = [\s\S]*?^function drawDog\([\s\S]*?^\}\n"]
        for cut in cuts:
            self.assertIn("/" + cut.replace("\\n", "\\n") + "/m", script, cut)   # the script cuts by the same patterns
        source = "".join(re.search(cut, text, re.M).group(0) for cut in cuts)
        state = re.search(r"const STATE = \{ pose: \"(\w+)\", yaw: ([\d.]+), headYaw: ([\d.]+), headPitch: ([\d.]+), scale: (\d+) \};", script)
        self.assertEqual(state.group(1), "sit")
        as_json = '{"pose":"%s","yaw":%s,"headYaw":%s,"headPitch":%s,"scale":%s}' % state.groups()
        want = hashlib.sha256((source + as_json).encode()).hexdigest()
        for b in self.breeds():
            recorded = re.search(rb"tEXtSource\x00([0-9a-f]{64})", static(f"dogs/{b}.png"))
            self.assertIsNotNone(recorded, b)
            self.assertEqual(recorded.group(1).decode(), want, b)

    def test_the_pose_is_one_the_scene_uses(self):
        with open(os.path.join(ROOT, "functions", "static", "character.js"), encoding="utf-8") as f:
            text = f.read()
        with open(SCRIPT, encoding="utf-8") as f:
            script = f.read()
        yaw, head, pitch = map(float, re.search(r"yaw: ([\d.]+), headYaw: ([\d.]+), headPitch: ([\d.]+)", script).groups())
        self.assertIn("rest ? 0.87", text)                                    # the resting three-quarter view
        self.assertEqual(yaw, 0.87)
        self.assertIn("d.facing * 0.4 * Math.sin(clock * 0.8)", text)         # how far the sitting dog looks about
        self.assertLessEqual(abs(head - yaw), 0.4)
        self.assertLessEqual(pitch, float(re.search(r"tip: ([\d.]+)", text).group(1)))


if __name__ == "__main__":
    unittest.main()
