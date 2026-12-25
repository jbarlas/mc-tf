#!/usr/bin/env python3
"""Serve the real page handler (functions/main.py) on this machine for tests/browser/seed.mjs.

The cloud is stubbed the way the unit tests stub it (tests/helpers.py), so no Google call is made
and nothing leaves this machine. Every header the page sets goes out unchanged: the seed viewer
depends on its Content-Security-Policy, so the browser must see the real one.

    python3 tests/browser/seed_server.py [port] [running]     then http://127.0.0.1:8823/seed

It doubles as a local preview to click through by hand: the title page is at /#k=friend-token
(a friend's view; the server "asleep", or "running" with the second argument). Local only: it
listens on this machine alone, holds no secret and no real data.

GET /__seen lists every request this server has answered (for the "no requests" check).
"""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, unquote, urlparse

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from helpers import FakeCompute, FakeRequest, load_main  # noqa: E402

main = load_main()
main._api = FakeCompute(main, status="RUNNING" if "running" in sys.argv[2:] else "TERMINATED")
main.ping_cached = lambda host, port: None
SEEN = []


class Handler(BaseHTTPRequestHandler):
    def answer(self, method):
        url = urlparse(self.path)
        if url.path == "/__seen":
            body, status, headers = json.dumps(SEEN).encode(), 200, {"Content-Type": "application/json", "Cache-Control": "no-store"}
        else:
            n = int(self.headers.get("Content-Length") or 0)
            # the path decoded, as the real server hands it to the function
            req = FakeRequest(method, unquote(url.path), self.headers.get("X-Key"), raw=self.rfile.read(n) if n else b"",
                              headers={"X-Forwarded-For": self.client_address[0]}, host=self.headers.get("Host") or "",
                              args=dict(parse_qsl(url.query)))
            body, status, headers = main.page(req)
            body = body.encode() if isinstance(body, str) else body
            SEEN.append({"method": method, "path": url.path, "query": url.query, "status": status, "key": bool(self.headers.get("X-Key")),
                         "cookie": bool(self.headers.get("Cookie")), "body": n})
        self.send_response(status)
        for k, v in (headers.items() if isinstance(headers, dict) else headers):
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if method != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        self.answer("GET")

    def do_HEAD(self):
        self.answer("HEAD")

    def do_POST(self):
        self.answer("POST")

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8823
    print(f"seed viewer test server on http://localhost:{port}/seed", flush=True)
    ThreadingHTTPServer(("localhost", port), Handler).serve_forever()
