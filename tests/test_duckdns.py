"""Fixed server name through DuckDNS: background update, retries, masking, gating."""

import base64
import contextlib
import io
import json
import os
import re
import unittest

from helpers import ROOT, FakeCompute, FakeRequest, load_main

TOKEN = "0a1b2c3d-1111-2222-3333-444455556666"
OWNER, FRIEND = "owner-token", "friend-token"


class Resp:
    def __init__(self, code, text):
        self.status_code, self.text = code, text


class DuckBase(unittest.TestCase):
    def setUp(self):
        self.main = m = load_main(DUCKDNS_DOMAINS="myserver,my-server", DUCKDNS_SECRET="mc-duckdns-token")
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
        self.sleeps = []
        m.time.sleep = self.sleeps.append

        m._spawn = lambda fn: fn()  # run the background update inline, so tests are deterministic

    def tearDown(self):
        self.main.time.sleep = lambda s: None  # time is shared; undo the recording stub
        for k in ("DUCKDNS_DOMAINS", "DUCKDNS_SECRET"):
            os.environ.pop(k, None)

    def status(self, key=OWNER):
        out, code, _ = self.main.page(FakeRequest("GET", "/api/status", key))
        self.assertEqual(code, 200)
        return json.loads(out)


class Update(DuckBase):
    def test_name_becomes_the_address_once_duckdns_has_the_ip(self):
        st = self.status(FRIEND)
        url, params, kw = self.calls[0]
        self.assertEqual(url, "https://www.duckdns.org/update")
        self.assertEqual(params, {"domains": "myserver,my-server", "token": TOKEN, "ip": "203.0.113.7"})
        self.assertEqual((kw["timeout"], kw["allow_redirects"]), (5, False))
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

    def test_not_while_stopped(self):
        self.api.inst["status"] = "TERMINATED"
        st = self.status()
        self.assertEqual((self.calls, st["address"]), ([], None))

    def test_retries_with_backoff_then_succeeds(self):
        self.replies = [ConnectionError("boom"), Resp(502, "bad gateway"), Resp(200, "OK")]
        st = self.status()
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.sleeps[:3], [0, 2, 4])
        self.assertEqual(st["address"], "myserver.duckdns.org")

    def test_gives_up_quietly_and_keeps_the_ip(self):
        self.replies = [Resp(503, "x")] * 10
        st = self.status()
        self.assertEqual(len(self.calls), len(self.main.DUCKDNS_BACKOFF))
        self.assertEqual(st["address"], "203.0.113.7")
        self.assertIn("Couldn't reach DuckDNS", st["dns_error"])

    def test_ko_pauses_and_is_shown_to_the_owner_only(self):
        self.replies = [Resp(200, "KO")]
        st = self.status()
        self.assertEqual((len(self.calls), st["address"]), (1, "203.0.113.7"))
        self.assertIn("KO", st["dns_error"])
        self.assertNotIn("dns_error", self.status(FRIEND))
        self.status()
        self.assertEqual(len(self.calls), 1)  # no hammering after KO

    def test_no_token_yet(self):
        self.secret = None
        st = self.status()
        self.assertEqual(self.calls, [])
        self.assertIn("token isn't set", st["dns_error"])
        self.assertEqual(st["address"], "203.0.113.7")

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


class Secrecy(DuckBase):
    def test_token_never_printed(self):
        self.replies = [ConnectionError(f"HTTPSConnectionPool: /update?domains=myserver&token={TOKEN}&ip=1")] * 3 + \
                       [Resp(200, f"KO {TOKEN}")]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.status()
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
        st = json.loads(m.page(FakeRequest("GET", "/api/status", OWNER))[0])
        self.assertEqual((st["fixed_name"], st["address"]), (None, "203.0.113.7"))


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
        self.assertGreaterEqual(html.count('class="fixedName"'), 3)


if __name__ == "__main__":
    unittest.main()
