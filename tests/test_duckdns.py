"""Fixed server name through DuckDNS: in-request tries, backoff, clearing on stop, masking, gating."""

import base64
import contextlib
import io
import json
import os
import re
import types
import unittest

from helpers import MOD_EMAIL, ROOT, FakeCompute, FakeRequest, id_token, load_main

TOKEN = "0a1b2c3d-1111-2222-3333-444455556666"
from helpers import FRIEND, OWNER  # the same key; OWNER is also signed in as the owner (helpers.Caller)


class Resp:
    def __init__(self, code, text):
        self.status_code, self.text = code, text


class DuckBase(unittest.TestCase):
    def setUp(self):
        self.main = m = load_main(DUCKDNS_DOMAINS="myserver,my-server", DUCKDNS_SECRET="mc-duckdns-token",
                                  MODERATOR_EMAILS=MOD_EMAIL)
        m.ping_cached = lambda h, p: {"online": 0, "max": 10, "version": "1.20.1"}
        self.api = FakeCompute(m, status="RUNNING")
        self.secret = TOKEN
        self.secret_reads = 0

        def api(method, url, timeout=15, **kw):
            if "secretmanager.googleapis.com" in url:
                self.secret_reads += 1
                self.assertTrue(url.endswith("/secrets/mc-duckdns-token/versions/latest:access"))
                if self.secret is None:
                    raise m.NotFound("no version")
                return {"payload": {"data": base64.b64encode(self.secret.encode()).decode()}}
            return self.api(method, url, timeout, **kw)
        m._api = api
        self.calls, self.replies = [], []

        def get(url, params=None, **kw):
            self.calls.append((url, dict(params or {}), kw))
            r = self.replies.pop(0) if self.replies else Resp(200, "OK")
            if isinstance(r, Exception):
                raise r
            return r
        m.requests.get = get
        # A fake clock for this module only (the real time module is shared by all tests).
        self.now = 1_000_000.0
        m.time = types.SimpleNamespace(time=lambda: self.now, sleep=lambda s: None)

    def tearDown(self):
        for k in ("DUCKDNS_DOMAINS", "DUCKDNS_SECRET", "MODERATOR_EMAILS"):
            os.environ.pop(k, None)

    def advance(self, seconds):
        self.now += seconds

    def status(self, key=OWNER):
        gtoken = id_token() if key is OWNER else None  # the owner also signs in with Google
        out, code, _ = self.main.page(FakeRequest("GET", "/api/status", key, gtoken=gtoken))
        self.assertEqual(code, 200)
        return json.loads(out)


class Update(DuckBase):
    def test_name_becomes_the_address_once_duckdns_has_the_ip(self):
        st = self.status(FRIEND)
        url, params, kw = self.calls[0]
        self.assertEqual(url, "https://www.duckdns.org/update")
        self.assertEqual(params, {"domains": "myserver,my-server", "token": TOKEN, "ip": "203.0.113.7"})
        self.assertEqual((kw["timeout"], kw["allow_redirects"]), ((3, 3), False))
        self.assertEqual((st["address"], st["ip_address"], st["fixed_name"]),
                         ("myserver.duckdns.org", "203.0.113.7", "myserver.duckdns.org"))
        self.assertNotIn("dns_error", st)

    def test_only_when_the_ip_changes(self):
        self.status()
        self.status()
        self.assertEqual(len(self.calls), 1)
        self.api.inst["networkInterfaces"][0]["accessConfigs"][0]["natIP"] = "203.0.113.99"
        self.status()
        self.assertEqual([c[1]["ip"] for c in self.calls], ["203.0.113.7", "203.0.113.99"])

    def test_cleared_when_the_server_stops(self):
        self.status()
        self.api.inst["status"] = "TERMINATED"
        st = self.status()
        self.assertEqual(self.calls[-1][1], {"domains": "myserver,my-server", "token": TOKEN, "clear": "true"})
        self.assertEqual(st["address"], None)
        self.status()
        self.assertEqual(len(self.calls), 2)            # once
        # Friends who saved it are told to keep using the name while it's asleep.
        self.assertEqual(st["fixed_name"], "myserver.duckdns.org")
        self.api.inst["status"] = "RUNNING"
        self.status()
        self.assertEqual(self.calls[-1][1]["ip"], "203.0.113.7")

    def test_nothing_while_starting_without_an_ip(self):
        self.api.inst["status"] = "STAGING"
        self.api.inst["networkInterfaces"][0]["accessConfigs"] = [{}]
        self.status()
        self.assertEqual(self.calls, [])

    def test_one_try_per_poll_with_backoff_then_success(self):
        self.replies = [ConnectionError("boom"), Resp(502, "bad gateway"), Resp(200, "OK")]
        st = self.status()
        self.assertEqual((len(self.calls), st["address"]), (1, "203.0.113.7"))
        self.assertIn("Couldn't reach DuckDNS", st["dns_error"])
        self.status()                      # not due yet (2 s backoff)
        self.assertEqual(len(self.calls), 1)
        self.advance(2)
        self.status()                      # 2nd try: 502
        self.advance(3)
        self.status()                      # not due (4 s backoff)
        self.assertEqual(len(self.calls), 2)
        self.advance(1)
        st = self.status()                 # 3rd try: OK
        self.assertEqual((len(self.calls), st["address"]), (3, "myserver.duckdns.org"))
        self.assertIsNone(st["dns_error"])

    def test_cooldown_after_retries_fail(self):
        self.replies = [Resp(503, "x")] * 20
        for _ in range(200):               # ~10 min of 3 s polls
            self.status()
            self.advance(3)
        # 6 tries of the round (0, 2, 4, 8, 16, 32 s), then one per 5-minute cooldown
        self.assertLessEqual(len(self.calls), 8)
        self.assertGreaterEqual(len(self.calls), 7)
        st = self.status()
        self.assertEqual(st["address"], "203.0.113.7")

    def test_ko_pauses_and_is_shown_to_the_owner_only(self):
        self.replies = [Resp(200, "KO")]
        st = self.status()
        self.assertEqual((len(self.calls), st["address"]), (1, "203.0.113.7"))
        self.assertIn("KO", st["dns_error"])
        self.assertNotIn("dns_error", self.status(FRIEND))
        out, _, _ = self.main.page(FakeRequest("GET", "/api/status", FRIEND, gtoken=id_token(email=MOD_EMAIL)))
        mod = json.loads(out)
        self.assertEqual(mod["role"], "moderator")
        self.assertNotIn("dns_error", mod)              # owner only (PERMS["dns.error"])
        self.advance(599)
        self.status()
        self.assertEqual(len(self.calls), 1)  # no hammering after KO
        self.advance(2)
        self.status()
        self.assertEqual(len(self.calls), 2)

    def test_no_token_yet_retries_within_a_minute(self):
        self.secret = None
        st = self.status()
        self.assertEqual(self.calls, [])
        self.assertIn("token isn't set", st["dns_error"])
        self.assertEqual(st["address"], "203.0.113.7")
        self.secret = TOKEN                # the owner adds it
        self.advance(61)
        st = self.status()
        self.assertEqual(st["address"], "myserver.duckdns.org")

    def test_unreadable_secret_has_its_own_message(self):
        m = self.main

        def denied(method, url, timeout=15, **kw):
            if "secretmanager" in url:
                raise m.ComputeError("GET latest:access: HTTP 400: version is disabled")
            return self.api(method, url, timeout, **kw)
        m._api = denied
        st = self.status()
        self.assertIn("Couldn't read the DuckDNS token", st["dns_error"])
        self.assertEqual(self.calls, [])

    def test_does_not_slow_down_start(self):
        self.api.inst["status"] = "TERMINATED"
        self.main.check_rate_limit = lambda inst: None
        out, code, _ = self.main.page(FakeRequest("POST", "/api/start", OWNER, gtoken=id_token()))
        self.assertEqual(code, 200)
        self.assertEqual([c for c in self.calls if "ip" in c[1]], [])  # only GET /api/status tries

    def test_malformed_token_is_never_sent(self):
        self.secret = "abc&ip=1.2.3.4"
        self.status()
        self.assertEqual(self.calls, [])

    def test_token_with_trailing_newline_is_trimmed(self):
        self.secret = TOKEN + "\n"
        self.status()
        self.assertEqual(self.calls[0][1]["token"], TOKEN)

    def test_secret_read_is_cached(self):
        self.status()
        self.api.inst["networkInterfaces"][0]["accessConfigs"][0]["natIP"] = "203.0.113.99"
        self.status()
        self.assertEqual(self.secret_reads, 1)


class WhatPeopleSee(DuckBase):
    def test_help_name_only_after_a_successful_update(self):
        self.secret = None                              # update can't work
        st = self.status(FRIEND)
        self.assertIsNone(st["fixed_name"])             # help keeps saying "copy the address"
        self.assertTrue(st["fixed_name_set"])           # but the sign already reserves its height
        self.api.inst["status"] = "TERMINATED"
        self.assertIsNone(self.status(FRIEND)["fixed_name"])

    def test_name_stays_usable_for_the_session_once_it_worked(self):
        self.status(FRIEND)                             # update OK
        self.api.inst["networkInterfaces"][0]["accessConfigs"][0]["natIP"] = "203.0.113.99"
        self.replies = [Resp(503, "x")]                 # new IP, DuckDNS not updated yet
        st = self.status(FRIEND)
        # The address is the IP until DuckDNS has it, but the help keeps "save the name once".
        self.assertEqual((st["address"], st["fixed_name"]), ("203.0.113.99", "myserver.duckdns.org"))

    def test_no_stale_error_while_off(self):
        self.replies = [Resp(503, "x")]
        self.assertIsNotNone(self.status()["dns_error"])
        self.api.inst["status"] = "TERMINATED"
        self.assertIsNone(self.status()["dns_error"])


class Secrecy(DuckBase):
    def test_token_never_printed(self):
        self.replies = [ConnectionError(f"HTTPSConnectionPool: /update?domains=myserver&token={TOKEN}&ip=1")] * 3 + \
                       [Resp(200, f"KO {TOKEN}")]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            for _ in range(6):
                self.status()
                self.advance(40)
        out = buf.getvalue()
        self.assertIn("duckdns:", out)
        self.assertNotIn(TOKEN, out)
        self.assertNotIn(TOKEN[:8], out)

    def test_mask(self):
        m = self.main
        self.assertEqual(m.mask(f"x {TOKEN} y", TOKEN), "x *** y")
        self.assertEqual(m.mask("GET /update?token=secret123&ip=1", None), "GET /update?token=***&ip=1")

    def test_token_not_in_any_response(self):
        st = self.status()
        self.assertNotIn(TOKEN, json.dumps(st))


class Names(unittest.TestCase):
    def tearDown(self):
        os.environ.pop("DUCKDNS_DOMAINS", None)
        os.environ.pop("DUCKDNS_SECRET", None)

    def test_any_invalid_name_turns_it_off(self):
        m = load_main(DUCKDNS_DOMAINS="good,Bad_Name", DUCKDNS_SECRET="s")
        self.assertFalse(m.dns_enabled())

    def test_first_name_is_shown(self):
        m = load_main(DUCKDNS_DOMAINS="first,second", DUCKDNS_SECRET="s")
        self.assertEqual(m.fixed_name(), "first.duckdns.org")


class Disabled(unittest.TestCase):
    def test_off_without_domain(self):
        m = load_main()
        m._api = FakeCompute(m, status="RUNNING")
        m.ping_cached = lambda h, p: None
        m.requests.get = lambda *a, **k: self.fail("no DuckDNS call when the feature is off")
        st = json.loads(m.page(FakeRequest("GET", "/api/status", OWNER, gtoken=id_token()))[0])
        self.assertEqual((st["fixed_name"], st["address"]), (None, "203.0.113.7"))
        self.assertFalse(st["fixed_name_set"])


class Terraform(unittest.TestCase):
    def read(self, name):
        with open(os.path.join(ROOT, name)) as f:
            return f.read()

    def test_secret_created_empty_and_scoped(self):
        page = self.read("page.tf")
        self.assertIn('resource "google_secret_manager_secret" "duckdns_token"', page)
        self.assertNotRegex(page, r'google_secret_manager_secret_version"\s+"duckdns')  # value set by the owner only
        block = re.search(r'resource "google_secret_manager_secret_iam_member" "page_duckdns_token" \{(.*?)\n\}',
                          page, re.S).group(1)
        self.assertIn("duckdns_token[0].id", block)
        self.assertIn("roles/secretmanager.secretAccessor", block)
        self.assertNotIn("DUCKDNS_TOKEN", page)  # never a plain env var

    def test_token_command_reads_stdin_not_args(self):
        out = self.read("outputs.tf")
        cmd = re.search(r'output "duckdns_token_cmd" \{.*?value\s*=\s*(.*?)\n\}', out, re.S).group(1)
        self.assertIn("read -rs", cmd)
        self.assertIn("--data-file=-", cmd)
        self.assertIn("--configuration ${var.gcloud_configuration}", cmd)


class Page(unittest.TestCase):
    def test_help_switches_to_save_the_name_once(self):
        with open(os.path.join(ROOT, "functions", "static", "index.html")) as f:
            html = f.read()
        self.assertIn('class="tipbox name-only"', html)
        self.assertIn('class="tipbox ip-only"', html)
        self.assertEqual(html.count('class="fixedName"'), 1)   # named once, in the Add Server step
        # Each kind of address gets its own steps: Add Server with the name, Direct Connection with an IP.
        named = html[html.index('<ol class="name-only">'):html.index('class="tipbox name-only"')]
        by_ip = html[html.index('<ol class="ip-only">'):html.index('class="tipbox ip-only"')]
        self.assertIn("Add Server", named)
        self.assertNotIn("Direct Connection", named)
        self.assertIn("Direct Connection", by_ip)
        self.assertNotIn("fixedName", by_ip)

    def test_no_address_changes_tip_on_the_loading_screen(self):
        with open(os.path.join(ROOT, "functions", "static", "index.html")) as f:
            html = f.read()
        loading = html[html.index('id="loadingScreen"'):html.index("MENU SCREENS")]
        self.assertNotIn("Tip:", loading)
        self.assertNotIn("changes every session", loading)
        self.assertNotIn("load-tip", html)
        # The IP fallback row is on the title plaque and on the "Address is ready" box.
        plaque = html[html.index('id="plaque"'):html.index("</section>", html.index('id="plaque"'))]
        for part in (plaque, loading):
            self.assertIn('class="ipfb" hidden', part)
            self.assertNotIn("If that doesn't connect", part)        # replaced by a small "or" divider
            self.assertIn('<p class="ipfb-or">or</p>', part)
            self.assertNotIn("minibtn", part)   # no copy buttons: the address text itself copies
            # The IP is a copy button itself, described by its tooltip; (i) opens the tooltip on touch.
            tip = re.search(r'<span class="ipfb-tip" role="tooltip" id="(ipTip\d)">([^<]+)</span>', part)
            self.assertEqual(tip.group(2), "Backup address: changes every time the server starts")
            self.assertRegex(part, r'<code class="ipfbText copyable" role="button" tabindex="0" aria-describedby="%s">' % tip.group(1))
            self.assertRegex(part, r'<button class="infobtn" type="button" aria-label="[^"]+" aria-describedby="%s" aria-expanded="false">' % tip.group(1))
        self.assertIn('id="loadAddrText" class="copyable" role="button" tabindex="0" title="Click to copy"', loading)


if __name__ == "__main__":
    unittest.main()
