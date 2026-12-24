"""The page behind Firebase Hosting (https://<site>.web.app, hosting.tf) and on its own
run.app address at the same time. Hosting forwards one cookie only ("__session"), is a CDN
(so nothing personal may be marked cacheable), and passes the address the browser used in
X-Forwarded-Host. No network: the Google modules are stubbed (tests/helpers.py)."""

import json
import os
import re
import unittest
from urllib.parse import parse_qsl, urlencode, urlsplit

from helpers import PAGE_KEY as KEY, ROOT, FakeCompute, FakeRequest, id_token, load_main
from test_signin import cookies_of

WEB = "milkbucket.web.app"
RUN = "mc-start-page-abc123xyz-ue.a.run.app"       # the address Terraform prints (service_config.uri)
RUN2 = "mc-start-page-123456789012.us-east1.run.app"  # the same service's regional address (exact, from Terraform)


def via_hosting(method, path, key=None, body=None, **kw):
    """A request as Hosting hands it on: Host is the run.app one, the browser's is forwarded."""
    headers = {"X-Forwarded-Host": WEB, **kw.pop("headers", {})}
    return FakeRequest(method, path, key, body, host=RUN, headers=headers, **kw)


class Hosted(unittest.TestCase):
    def setUp(self):
        self.main = load_main(K_SERVICE="mc-start-page", PAGE_HOSTS=f"{WEB},{RUN2}")
        self.main._api = FakeCompute(self.main)
        self.main.ping_cached = lambda host, port: None

    def tearDown(self):
        os.environ.pop("K_SERVICE", None)

    def host(self, host, forwarded=None):
        headers = {} if forwarded is None else {"X-Forwarded-Host": forwarded}
        return self.main.page_host(FakeRequest("GET", "/", host=host, headers=headers))

    def test_only_its_own_addresses(self):
        for host, fwd, want in (
                (RUN, None, RUN), (RUN2, None, RUN2), (RUN.upper(), None, RUN),
                (RUN, WEB, WEB), (RUN, RUN2, RUN2), (WEB, None, WEB),
                # the forwarded address is believed only if it is ours; it never falls back to Host
                (RUN, "evil.example", None), (RUN, "", None), (RUN, f"evil.example, {WEB}", None),
                (RUN, f"{WEB}, evil.example", None), (RUN, WEB + ".evil.example", None), (RUN, "x" + WEB, None),
                (RUN, "milkbucket.firebaseapp.com", None),
                # someone else's service, a look-alike, or no service at all
                ("other-service-abc123xyz-ue.a.run.app", None, None), ("mc-start-page.run.app", None, None),
                ("mc-start-page-abc.run.app.evil.example", None, None), ("evil.example", None, None),
                ("mc-start-pagex-abc123-ue.a.run.app", None, None),
                ("xmc-start-page-abc123-ue.a.run.app", None, None), ("mc-start-page-abc_123-ue.a.run.app", None, None),
                # only the two exact shapes: <service>-<hash>-<region code>.a.run.app, and the regional one from the list
                ("mc-start-page-999999999999.us-east1.run.app", None, None), ("mc-start-page-123456789012.us-west1.run.app", None, None),
                ("mc-start-page-abc123xyz-ue.b.run.app", None, None), ("mc-start-page-abc123xyz-ue.x.a.run.app", None, None),
                ("mc-start-page-abc123xyz.a.run.app", None, None), ("mc-start-page-abc-123-xyz-ue.a.run.app", None, None),
                ("mc-start-page-abc123xyz-ue1.a.run.app", None, None), ("mc-start-page-abc-ue.a.run.app", None, None),
                ("mc-start-page-abc123xyz-ue.a.run.app:8443", None, None),
                # on Cloud Run there is no localhost
                ("localhost:8080", None, None), ("127.0.0.1", None, None), (RUN, "localhost", None),
                ("", None, None), ("a b", None, None), ("x" * 300 + ".run.app", None, None)):
            self.assertEqual(self.host(host, fwd), want, (host, fwd))

    def test_off_cloud_run_only_the_list_and_localhost(self):
        main = load_main()   # the default test environment: PAGE_HOSTS=page.example, no K_SERVICE
        for host, want in (("page.example", "https://page.example"), ("localhost:8080", "http://localhost:8080"),
                           ("127.0.0.1", "http://127.0.0.1"), (RUN, None), ("evil.example", None)):
            self.assertEqual(main.page_origin(FakeRequest("GET", "/", host=host)), want, host)
        self.assertEqual(load_main(PAGE_HOSTS=" , Bad Host,A.Example ,").PAGE_HOSTS, {"a.example"})

    def begin(self, req):
        out, code, headers = self.main.page(req)
        self.assertEqual(code, 200)
        return cookies_of(headers)["__session"][0], dict(parse_qsl(urlsplit(json.loads(out)["url"]).query))

    def test_sign_in_round_trip_on_each_address(self):
        for name, make, origin in (
                ("web.app", via_hosting, "https://" + WEB),
                ("run.app", lambda *a, **kw: FakeRequest(*a, host=RUN, **kw), "https://" + RUN)):
            flow, q = self.begin(make("POST", "/api/signin/start", KEY, {}, headers={"Origin": origin}))
            self.assertEqual(q["redirect_uri"], origin + "/signin", name)   # back to where the browser was
            token = id_token(nonce=q["nonce"])
            form = urlencode({"id_token": token, "state": q["state"]}).encode()
            # Google's POST: cross-site, so its Origin is Google's; /signin doesn't ask for the key
            _, code, headers = self.main.page(make("POST", "/signin", raw=form, cookies={"__session": flow},
                                                   headers={"Origin": "https://accounts.google.com"}))
            self.assertEqual((code, dict(headers)["Location"]), (303, "/"), name)   # relative: stays on that address
            session = cookies_of(headers)["__session"][0]
            self.assertEqual(session, "s." + token, name)
            out, code, _ = self.main.page(make("GET", "/api/status", KEY, cookies={"__session": session}))
            self.assertEqual((code, json.loads(out)["role"]), (200, "owner"), name)

    def test_an_attempt_ends_on_the_address_it_began_on(self):
        flow, q = self.begin(via_hosting("POST", "/api/signin/start", KEY, {}))
        form = urlencode({"id_token": id_token(nonce=q["nonce"]), "state": q["state"]}).encode()
        for name, req in (("the run.app address", FakeRequest("POST", "/signin", raw=form, cookies={"__session": flow}, host=RUN)),
                          ("an address that isn't ours", FakeRequest("POST", "/signin", raw=form, cookies={"__session": flow},
                                                                      host=RUN, headers={"X-Forwarded-Host": "evil.example"}))):
            _, code, headers = self.main.page(req)
            self.assertEqual((code, cookies_of(headers)["__session"][0]), (303, ""), name)   # over, not signed in
        _, code, headers = self.main.page(via_hosting("POST", "/signin", raw=form, cookies={"__session": flow}))
        self.assertTrue(cookies_of(headers)["__session"][0].startswith("s."))

    def test_origin_must_be_the_address_the_request_came_in_on(self):
        token = id_token()
        cases = (
            (via_hosting, "https://" + WEB, True), (via_hosting, None, True),
            (via_hosting, "https://" + RUN, False), (via_hosting, "http://" + WEB, False),
            (via_hosting, "https://evil.example", False), (via_hosting, "null", False),
            (lambda *a, **kw: FakeRequest(*a, host=RUN, **kw), "https://" + RUN, True),
            (lambda *a, **kw: FakeRequest(*a, host=RUN, **kw), "https://" + WEB, False),   # no Hosting in between
            # a made-up forwarded address: nothing is ours, so nothing with an Origin is answered
            (lambda *a, **kw: FakeRequest(*a, host=RUN, **{**kw, "headers": {**kw.get("headers", {}), "X-Forwarded-Host": "evil.example"}}),
             "https://evil.example", False),
        )
        for make, origin, ok in cases:
            for method, path, body in (("POST", "/api/stop", {}), ("POST", "/api/signout", {}), ("POST", "/api/signin/start", {}),
                                       ("GET", "/api/status", None)):
                code = self.main.page(make(method, path, KEY, body, gtoken=token, headers={"Origin": origin} if origin else {}))[1]
                self.assertEqual(code != 404, ok, (origin, path, code))

    def test_sign_in_cant_start_on_an_address_that_isnt_ours(self):
        req = FakeRequest("POST", "/api/signin/start", KEY, {}, host=RUN, headers={"X-Forwarded-Host": "evil.example"})
        out, code, headers = self.main.page(req)
        self.assertEqual(code, 409)
        self.assertNotIn("Set-Cookie", headers)

    def answers(self):
        """One of everything the page can answer with, as (what, headers)."""
        main, token = self.main, id_token()
        flow, q = self.begin(via_hosting("POST", "/api/signin/start", KEY, {}))
        form = urlencode({"id_token": id_token(nonce=q["nonce"]), "state": q["state"]}).encode()
        reqs = [("page", via_hosting("GET", "/")), ("404 page", via_hosting("GET", "/nope")), ("404 api", via_hosting("GET", "/api/nope")),
                ("no key", via_hosting("GET", "/api/status")), ("wrong key", via_hosting("GET", "/api/status", "wrong")),
                ("status friend", via_hosting("GET", "/api/status", KEY)),
                ("status owner", via_hosting("GET", "/api/status", KEY, gtoken=token)),
                ("logs", via_hosting("GET", "/api/logs", KEY, gtoken=token)),
                ("backups", via_hosting("GET", "/api/backups", KEY, gtoken=token)),
                ("start", via_hosting("POST", "/api/start", KEY, {})),
                ("stop refused", via_hosting("POST", "/api/stop", KEY, {})),
                ("players", via_hosting("POST", "/api/players", KEY, {"add": "Someone"}, gtoken=token)),
                ("bad body", via_hosting("POST", "/api/players", KEY, raw=b"{", gtoken=token)),
                ("skin bad", via_hosting("POST", "/api/skin", KEY, {"name": "!"})),
                ("signin start", via_hosting("POST", "/api/signin/start", KEY, {})),
                ("signin finish ok", via_hosting("POST", "/signin", raw=form, cookies={"__session": flow})),
                ("signin finish refused", via_hosting("POST", "/signin", raw=b"state=x", cookies={"__session": flow})),
                ("signin finish nothing", via_hosting("POST", "/signin", raw=b"state=x")),
                ("signout", via_hosting("POST", "/api/signout", KEY, {}, gtoken=token)),
                ("static, no version", via_hosting("GET", "/static/app.js")),
                ("static, old version", via_hosting("GET", "/static/app.js", args={"v": "0" * 10}))]
        reqs += [("static, current " + p, via_hosting("GET", p, args={"v": v})) for p, v in main.STATIC_VERSIONS.items()]
        out = []
        for what, req in reqs:
            _, _, headers = main.page(req)
            out.append((what, list(headers.items()) if isinstance(headers, dict) else list(headers)))
        return out

    def test_the_cdn_may_keep_versioned_static_files_and_nothing_else(self):
        seen = set()
        for what, headers in self.answers():
            cache = [v for k, v in headers if k == "Cache-Control"]
            self.assertEqual(len(cache), 1, what)
            public = what.startswith("static, current ")
            seen.add(public)
            if public:
                self.assertEqual(cache[0], "public, max-age=31536000, immutable", what)
                self.assertNotIn("Set-Cookie", dict(headers), what)   # the same bytes for everybody
            else:
                # "private": no shared cache may keep it. Hosting's CDN only keeps what says "public".
                self.assertRegex(cache[0], r"^private, (no-store|max-age=\d+)$", what)
                self.assertNotIn("public", cache[0], what)
                self.assertNotIn("s-maxage", cache[0], what)
                if not what.startswith(("static", "skin")):   # a skin miss: five minutes, in that browser only
                    self.assertEqual(cache[0], "private, no-store", what)
        self.assertEqual(seen, {True, False})

    def test_one_cookie_name_and_one_set_cookie_at_most(self):
        """Hosting hands on no cookie but "__session", so the page must never depend on another."""
        set_by = {}
        for what, headers in self.answers():
            cookies = [v for k, v in headers if k == "Set-Cookie"]
            self.assertLessEqual(len(cookies), 1, what)
            for c in cookies:
                name, attrs = c.split("=", 1)[0], {a.strip() for a in c.split(";")[1:]}
                self.assertEqual(name, "__session", what)
                self.assertTrue({"Secure", "HttpOnly", "Path=/"} <= attrs, (what, attrs))
                self.assertFalse([a for a in attrs if a.lower().startswith("domain")], what)   # this address only
                set_by[what] = c
        self.assertEqual(set(set_by), {"signin start", "signin finish ok", "signin finish refused", "signout"})
        # Lax for anything that lasts; None only for the ten-minute attempt, which has to survive Google's cross-site POST.
        self.assertIn("SameSite=None", set_by["signin start"])
        self.assertIn("Max-Age=600", set_by["signin start"])
        for what in ("signin finish ok", "signin finish refused", "signout"):
            self.assertIn("SameSite=Lax", set_by[what], what)
        with open(os.path.join(ROOT, "functions", "main.py")) as f:
            src = f.read()
        self.assertNotIn("__Host-", src.split('SESSION_COOKIE = "__session"')[1])   # no second cookie creeps back in
        self.assertEqual(len(re.findall(r"(?<!def )request_cookie\(request, (?!SESSION_COOKIE\))", src)), 0)

    def test_a_sign_in_cant_be_started_over_a_session_worth_keeping(self):
        """The attempt takes the session's place in the one cookie, so starting one and walking
        away would sign the owner out. Refused; an expired or nobody's session may be replaced."""
        for who, token, ok in (("owner", id_token(), False), ("moderator", id_token(email="mod@example.com"), False),
                               ("nobody here", id_token(email="stranger@example.com"), True),
                               ("expired", id_token(exp=1), True), ("not signed in", None, True)):
            main = self.main = load_main(K_SERVICE="mc-start-page", PAGE_HOSTS=WEB, MODERATOR_EMAILS="mod@example.com")
            out, code, headers = main.page(via_hosting("POST", "/api/signin/start", KEY, {}, gtoken=token))
            self.assertEqual((code == 200, "Set-Cookie" in headers), (ok, ok), who)
            if not ok:
                self.assertEqual(code, 409, who)
                self.assertNotIn("accounts.google.com", out, who)
        os.environ.pop("MODERATOR_EMAILS", None)

    def test_an_uncaught_error_still_leaves_with_the_headers(self):
        def boom(*a, **k):
            raise RuntimeError("secret detail 12345")
        self.main.get_instance = boom
        self.main.traceback.print_exc = lambda: None
        out, code, headers = self.main.page(via_hosting("GET", "/api/status", KEY))
        self.assertEqual((code, headers["Cache-Control"], headers["Content-Type"]), (500, "private, no-store", "application/json"))
        self.assertNotIn("12345", out)
        self.main._versioned = None
        self.main.INDEX_HEADERS = None   # make the page itself fail
        out, code, headers = self.main.page(via_hosting("GET", "/"))
        self.assertEqual((code, headers["Cache-Control"], headers["X-Content-Type-Options"]), (500, "private, no-store", "nosniff"))
        self.assertIn("Content-Security-Policy", headers)

    def test_nothing_lives_under_the_prefix_firebase_keeps(self):
        paths = [p for _, p in self.main.ROUTES] + list(self.main.STATIC) + list(self.main.ACTIONS) + ["/signin", "/"]
        self.assertFalse([p for p in paths if p.startswith("/__")])
        with open(os.path.join(ROOT, "functions", "static", "index.html")) as f:
            self.assertNotIn('"/__', f.read())
        body, code, headers = self.main.page(via_hosting("GET", "/__/firebase/init.json"))   # if one ever arrived: the plain 404
        self.assertEqual((code, body, headers["Cache-Control"]), (404, self.main.NOT_FOUND_PAGE, "private, no-store"))

    def test_the_old_cookies_mean_nothing_now(self):
        out, code, _ = self.main.page(via_hosting("GET", "/api/status", KEY, cookies={"__Host-mc-g": id_token()}))
        self.assertEqual((code, json.loads(out)["role"]), (200, "friend"))


class Terraform(unittest.TestCase):
    """What the .tf files must keep saying (text checks; nothing here plans or applies)."""

    def read(self, name):
        with open(os.path.join(ROOT, name)) as f:
            return f.read()

    def test_hosting_is_optional_and_sends_everything_to_the_page(self):
        tf, var = self.read("hosting.tf"), self.read("variables.tf")
        block = var.split('variable "hosting_site_id"')[1]
        self.assertRegex(block, r"default\s*=\s*null")                       # off unless asked for
        for res in ("google_firebase_hosting_site", "google_firebase_hosting_version", "google_firebase_hosting_release"):
            body = tf.split(f'resource "{res}" "page"')[1].split("\nresource ")[0]
            self.assertRegex(body, r"count\s*=\s*local\.hosting \? 1 : 0", res)
            self.assertRegex(body, r"provider\s*=\s*google-beta", res)
        self.assertRegex(tf, r'glob\s*=\s*"\*\*"')
        self.assertRegex(tf, r"region\s*=\s*var\.gcp_region")
        self.assertEqual(len(re.findall(r"\brewrites\s*{", tf)), 1)          # one rule: nothing is served by Hosting itself
        # Firebase was added to the project by hand; Terraform must never try to create it again.
        for name in os.listdir(ROOT):
            if name.endswith(".tf"):
                self.assertNotRegex(self.read(name), r'resource\s+"google_firebase_project"', name)

    def test_the_page_is_told_its_hosting_address_and_the_link_uses_it(self):
        page = self.read("page.tf")
        self.assertRegex(page, r'PAGE_HOSTS\s*=\s*join\(",", compact\(\[local\.hosting_host, local\.page_regional_host\]\)\)')
        self.assertIn('"${local.page_function_name}-${data.google_project.this.number}.${var.gcp_region}.run.app"', page)
        # the project's default site can't be made (or deleted) here
        self.assertRegex(self.read("hosting.tf"), r"condition\s*=\s*var\.hosting_site_id != var\.gcp_project")
        self.assertRegex(self.read("hosting.tf"), r'hosting_host\s*=\s*local\.hosting \? "\$\{var\.hosting_site_id\}\.web\.app" : ""')
        out = self.read("outputs.tf")
        link = out.split('output "start_link"')[1].split("\noutput ")[0]
        self.assertIn('"${local.page_url}/#k=${local.start_token}"', link)   # the key stays in the fragment
        self.assertRegex(link, r"sensitive\s*=\s*true")
        self.assertIn("firebasehosting.googleapis.com", self.read("main.tf"))


if __name__ == "__main__":
    unittest.main()
