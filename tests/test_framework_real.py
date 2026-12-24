"""The page as functions-framework really serves it: the app is built by the real, pinned
functions-framework (and Flask), the way Cloud Run does, and asked over WSGI. The other tests
call page() directly, which can't show what the framework answers on its own: Flask's built-in
/static route (files with none of our headers) and the framework's bare 404s.

Each check runs in a process of its own (the other tests put stubs in sys.modules). Runs wherever
functions-framework is installed; CI installs functions/requirements.txt and sets
REQUIRE_REAL_FRAMEWORK=1 so it can't be skipped there. No network, no cloud access.
"""
import json
import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FUNCTIONS = os.path.join(ROOT, "functions")
HAVE = subprocess.run([sys.executable, "-c", "import functions_framework, flask"], capture_output=True).returncode == 0
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")

# Runs in the child: build the app as the framework's own launcher does (create_app with the
# target and the source file, from the source folder), ask it, print what came back.
CHILD = r"""
import json, sys
import functions_framework
app = functions_framework.create_app(target=sys.argv[1], source="main.py", signature_type="http")
client = app.test_client()
out = []
for method, path in json.loads(sys.argv[2]):
    r = client.open(path, method=method)
    out.append({"code": r.status_code, "headers": dict(r.headers), "body": r.get_data().decode("latin1")})
import main  # the module the framework loaded, for the expected bodies
m = sys.modules.get("main") or main
print("RESULT" + json.dumps({"answers": out, "rules": sorted(str(r) for r in app.url_map.iter_rules()),
    "static_folder": app.static_folder,
    "pages": {"404": m.NOT_FOUND_PAGE.decode(), "405": m.WRONG_METHOD_PAGE.decode()},
    "version": m.STATIC_VERSIONS["/static/app.css"], "css": m.STATIC["/static/app.css"][0].decode("latin1")}))
"""


def ask(requests, target="page"):
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "VIRTUAL_ENV", "SYSTEMROOT")}
    env.update({"PROJECT": "test-project", "ZONE": "test-zone", "INSTANCE": "mc", "START_TOKEN": "friend-token",
                "BUDGET_AMOUNT": "15", "FUNCTION_TARGET": target, "PYTHONPATH": FUNCTIONS})
    r = subprocess.run([sys.executable, "-c", CHILD, target, json.dumps(requests)], cwd=FUNCTIONS, env=env,
                       capture_output=True, text=True, timeout=120)
    lines = [line for line in r.stdout.splitlines() if line.startswith("RESULT")]
    if r.returncode or not lines:
        raise AssertionError(f"the app didn't build or answer:\n{r.stdout}\n{r.stderr}")
    return json.loads(lines[-1][len("RESULT"):])


@unittest.skipUnless(HAVE or os.environ.get("REQUIRE_REAL_FRAMEWORK"), "functions-framework is not installed")
class Served(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.requests = [
            ["GET", "/static/app.css"], ["GET", "/static/app.css?v=VERSION"], ["GET", "/static/textures/sheet.png"],
            ["GET", "/static/nope.js"], ["GET", "/static/../main.py"], ["GET", "/static/"], ["POST", "/static/app.css"],
            ["GET", "/robots.txt"], ["GET", "/favicon.ico"], ["POST", "/robots.txt"],
            ["GET", "/foo"], ["GET", "/"], ["HEAD", "/"], ["HEAD", "/static/app.css"], ["POST", "/"],
            ["GET", "/api/nope"], ["GET", "/privacy"],
        ]
        first = ask([["GET", "/"]])
        cls.requests[1][1] = "/static/app.css?v=" + first["version"]
        cls.got = ask(cls.requests)
        cls.answers = {f"{m} {p.split('?')[0] + ('?v' if '?' in p else '')}": a for (m, p), a in zip(cls.requests, cls.got["answers"])}

    def check_ours(self, answer, cache="private, no-store"):
        h = answer["headers"]
        self.assertEqual((h.get("Content-Security-Policy"), h.get("X-Content-Type-Options"), h.get("Referrer-Policy"), h.get("X-Frame-Options"),
                          h.get("Cross-Origin-Resource-Policy"), h.get("Cache-Control")),
                         (CSP, "nosniff", "no-referrer", "DENY", "same-origin", cache))

    def test_flask_serves_nothing_itself(self):
        self.assertIsNone(self.got["static_folder"])
        self.assertFalse([r for r in self.got["rules"] if "static" in r], self.got["rules"])
        self.assertIn("/<path:path>", self.got["rules"])

    def test_static_files_come_from_the_page_with_its_headers_and_caching(self):
        plain, versioned, png = self.answers["GET /static/app.css"], self.answers["GET /static/app.css?v"], self.answers["GET /static/textures/sheet.png"]
        self.assertEqual((plain["code"], plain["body"]), (200, self.got["css"]))        # the stamped file, not the one on disk
        self.assertIn("?v=", plain["body"])
        self.check_ours(plain, "private, max-age=3600")
        self.assertEqual(versioned["code"], 200)
        self.check_ours(versioned, "public, max-age=31536000, immutable")
        self.assertEqual(plain["headers"]["Content-Type"], "text/css; charset=utf-8")
        self.assertEqual((png["code"], png["headers"]["Content-Type"]), (200, "image/png"))
        self.check_ours(png, "private, max-age=3600")
        for a in (plain, versioned, png):
            self.assertNotIn("ETag", a["headers"])            # Flask's own file serving adds these
            self.assertNotIn("Last-Modified", a["headers"])

    def test_unknown_addresses_get_our_404_page(self):
        for key in ("GET /static/nope.js", "GET /static/../main.py", "GET /static/", "GET /robots.txt", "GET /favicon.ico",
                    "POST /robots.txt", "GET /foo"):
            a = self.answers[key]
            self.assertEqual((a["code"], a["body"]), (404, self.got["pages"]["404"]), key)
            self.assertEqual(a["headers"]["Content-Type"], "text/html; charset=utf-8", key)
            self.check_ours(a)

    def test_wrong_method_and_head(self):
        for key in ("POST /static/app.css", "POST /"):
            a = self.answers[key]
            self.assertEqual((a["code"], a["body"], a["headers"].get("Allow")), (405, self.got["pages"]["405"], "GET, HEAD"), key)
            self.check_ours(a)
        get, head = self.answers["GET /"], self.answers["HEAD /"]
        self.assertEqual((get["code"], head["code"], head["body"]), (200, 200, ""))   # the body is left off
        self.assertEqual(head["headers"]["Content-Length"], str(len(get["body"])))
        self.check_ours(head)
        head = self.answers["HEAD /static/app.css"]
        self.assertEqual((head["code"], head["body"]), (200, ""))
        self.check_ours(head, "private, max-age=3600")

    def test_the_rest_is_unchanged(self):
        a = self.answers["GET /api/nope"]
        self.assertEqual((a["code"], json.loads(a["body"]), a["headers"]["Content-Type"]), (404, {"error": "Not found."}, "application/json"))
        self.check_ours(a)
        self.assertEqual(self.answers["GET /privacy"]["code"], 200)
        self.check_ours(self.answers["GET /privacy"])

    def test_the_other_functions_serve_no_files_either(self):
        got = ask([["GET", "/static/app.css"], ["GET", "/static/nope.js"]], target="backup")
        self.assertIsNone(got["static_folder"])
        for a in got["answers"]:
            self.assertEqual((a["code"], json.loads(a["body"])), (400, {"ok": False, "error": "failed"}))   # the function's own answer


if __name__ == "__main__":
    unittest.main()
