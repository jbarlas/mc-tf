#!/usr/bin/env python3
"""Serve the LIVE page (functions/main.py and functions/static) on this machine, for the browser tests.

It runs the real page handler with the cloud stubbed out the same way the unit tests do
(tests/helpers.py): no Google call is made, and /api/skin goes through the real proxy to the
made-up upstream in dev_server.py. Nothing leaves this machine.

    python3 live_server.py [port]     then open http://127.0.0.1:8813/#k=friend-token

LIVE_FIXED_NAME=1: the server is running and has a fixed name (DuckDNS, with the update stubbed
to succeed), for tests/tooltip.mjs.
"""
import os, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "tests"))
from helpers import FakeCompute, FakeRequest, load_main  # noqa: E402
import dev_server  # noqa: E402  (its made-up skins and fake Mojang)

FIXED = os.environ.get("LIVE_FIXED_NAME") == "1"
main = load_main(**({"DUCKDNS_DOMAINS": "myserver", "DUCKDNS_SECRET": "mc-duckdns-token"} if FIXED else {}))
main._api = FakeCompute(main, status="RUNNING") if FIXED else FakeCompute(main)
if FIXED:
    main.duckdns_update = lambda ip: None   # "DuckDNS said OK"; nothing leaves this machine
main.ping_cached = lambda host, port: None
main.skin._default_fetch = dev_server.fake_fetch
main.skin.IP_RATE_PER_MIN = main.skin.IP_LOOKUPS_PER_MIN = 100000   # test runs come from one address


class Handler(BaseHTTPRequestHandler):
    def answer(self, method):
        n = int(self.headers.get("Content-Length") or 0)
        from http.cookies import SimpleCookie
        fwd = {"X-Forwarded-For": self.client_address[0], **({"Origin": self.headers["Origin"]} if self.headers.get("Origin") else {})}
        req = FakeRequest(method, urlparse(self.path).path, self.headers.get("X-Key"), raw=self.rfile.read(n) if n else b"",
                          headers=fwd, host=self.headers.get("Host") or "",   # sign-in needs these three
                          cookies={k: v.value for k, v in SimpleCookie(self.headers.get("Cookie", "")).items()})
        body, status, headers = main.page(req)
        body = body.encode() if isinstance(body, str) else body
        self.send_response(status)
        for k, v in (headers.items() if isinstance(headers, dict) else headers):   # /signin answers with a list (two cookies)
            if k.lower() != "content-length":
                self.send_header(k, str(v))
        self.send_header("Content-Length", str(len(body)))
        self.end_headers(); self.wfile.write(body)

    def do_GET(self):
        self.answer("GET")

    def do_POST(self):
        self.answer("POST")

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8813
    print(f"http://127.0.0.1:{port}/#k=friend-token  (the live page, cloud stubbed, local only)")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
