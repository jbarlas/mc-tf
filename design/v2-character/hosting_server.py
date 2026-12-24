#!/usr/bin/env python3
"""The LIVE page twice on this machine, the way it is deployed with hosting_site_id set:

    http://127.0.0.1:8815/   the page's own address (stands in for ...run.app)
    http://localhost:8814/   the same page behind a stand-in for Firebase Hosting (...web.app)

The stand-in does to a request what Hosting does: it hands on no cookie except "__session",
puts the address the browser used in X-Forwarded-Host, and calls the page under the page's
own address. It also refuses to pass on a Set-Cookie with a response marked "public", which
a CDN would keep for everybody. The cloud is stubbed as in live_server.py; nothing leaves
this machine. For tests/hosting.mjs.

    python3 hosting_server.py [hosting port] [direct port]
"""
import json, os, sys, threading
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tests"))
from helpers import FakeCompute, FakeRequest, load_main  # noqa: E402

HOSTING_PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8814
DIRECT_PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 8815
DIRECT_HOST = f"127.0.0.1:{DIRECT_PORT}"

main = load_main()
main._api = FakeCompute(main)
main.ping_cached = lambda host, port: None
SEEN = []   # what reached the page: for the test to read at /__seen on the direct address


def handler(hosting):
    class Handler(BaseHTTPRequestHandler):
        def answer(self, method):
            url = urlparse(self.path)
            if not hosting and url.path == "/__seen":
                body = json.dumps(SEEN).encode()
                self.send_response(200); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
                return
            n = int(self.headers.get("Content-Length") or 0)
            cookies = {k: v.value for k, v in SimpleCookie(self.headers.get("Cookie", "")).items()}
            headers = {"X-Forwarded-For": self.client_address[0]}
            if self.headers.get("Origin"):
                headers["Origin"] = self.headers["Origin"]
            host = self.headers.get("Host") or ""
            if hosting:
                cookies = {k: v for k, v in cookies.items() if k == "__session"}
                headers["X-Forwarded-Host"], host = host, DIRECT_HOST
            req = FakeRequest(method, url.path, self.headers.get("X-Key"), raw=self.rfile.read(n) if n else b"",
                              headers=headers, host=host, cookies=cookies, args=dict(parse_qsl(url.query)))
            body, status, out = main.page(req)
            body = body.encode() if isinstance(body, str) else body
            out = list(out.items()) if isinstance(out, dict) else list(out)
            cache = dict(out).get("Cache-Control", "")
            SEEN.append({"via": "hosting" if hosting else "direct", "method": method, "path": url.path, "status": status,
                         "cookies": sorted(cookies), "cache": cache, "set": [v.split("=", 1)[0] for k, v in out if k == "Set-Cookie"]})
            self.send_response(status)
            for k, v in out:
                if k.lower() == "content-length" or (hosting and k == "Set-Cookie" and "public" in cache):
                    continue
                self.send_header(k, str(v))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers(); self.wfile.write(body)

        def do_GET(self):
            self.answer("GET")

        def do_POST(self):
            self.answer("POST")

        def log_message(self, *a):
            pass
    return Handler


if __name__ == "__main__":
    print(f"http://localhost:{HOSTING_PORT}/#k=friend-token (behind the Hosting stand-in)   "
          f"http://{DIRECT_HOST}/#k=friend-token (direct)   cloud stubbed, local only", flush=True)
    direct = ThreadingHTTPServer(("127.0.0.1", DIRECT_PORT), handler(False))
    threading.Thread(target=direct.serve_forever, daemon=True).start()
    ThreadingHTTPServer(("127.0.0.1", HOSTING_PORT), handler(True)).serve_forever()
