"""Test helpers: import functions/main.py and scripts/mc-agent.py with every
Google/GCP dependency stubbed, so tests never touch credentials or the network
(other than a local fake Minecraft server on 127.0.0.1)."""

import base64
import copy
import importlib.util
import json
import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FUNCTIONS = os.path.join(ROOT, "functions")

CLIENT_ID = "123456789012-abcdefghijklmnopqrstuvwxyz012345.apps.googleusercontent.com"
OWNER_EMAIL = "owner@example.com"
MOD_EMAIL = "mod@example.com"
FAKE_CERTS = {"kid-1": "pem"}


def _b64(obj):
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()


def _unb64(part):
    return json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))


def id_token(sig="good", alg="RS256", kid="kid-1", **claims):
    """A fake Google ID token for the stubbed google.auth.jwt below (signature "good" verifies)."""
    import time
    body = {"iss": "https://accounts.google.com", "aud": CLIENT_ID, "email": OWNER_EMAIL,
            "email_verified": True, "exp": int(time.time()) + 3000, "iat": int(time.time()) - 10, "sub": "1"}
    body.update(claims)
    return ".".join((_b64({"alg": alg, "kid": kid}), _b64({k: v for k, v in body.items() if v is not None}), sig))


def _fake_jwt():
    """Stands in for google.auth.jwt: same contract (signature, key id, exp, aud), no crypto."""
    import time
    jwt = types.ModuleType("google.auth.jwt")
    jwt.calls = []

    def decode_header(token):
        return _unb64(token.split(".")[0])

    def decode(token, certs=None, verify=True, audience=None, clock_skew_in_seconds=0):
        jwt.calls.append(token)
        head, body, sig = token.split(".")
        header, claims = _unb64(head), _unb64(body)
        if not verify or header.get("kid") not in certs:
            raise ValueError("Certificate for key id not found (or verify was turned off)")
        if sig != "good":
            raise ValueError("Could not verify token signature.")
        if claims["exp"] + clock_skew_in_seconds < time.time():
            raise ValueError("Token expired")
        if audience is not None and claims.get("aud") != audience:
            raise ValueError("Token has wrong audience")
        return claims
    jwt.decode_header, jwt.decode = decode_header, decode
    return jwt


def real_google_jwt():
    """The real google.auth.jwt and google.auth.crypt (None, None if google-auth isn't installed).

    Imported with our stubs out of the way; the modules keep working afterwards
    because they hold their own references to what they imported.
    """
    saved = {k: sys.modules.pop(k) for k in list(sys.modules) if k == "google" or k.startswith("google.")}
    try:
        import cryptography  # noqa: F401 - RS256 verification against x509 needs it
        from google.auth import crypt, jwt
        return jwt, crypt
    except ImportError:
        return None, None
    finally:
        for k in [k for k in sys.modules if k == "google" or k.startswith("google.")]:
            del sys.modules[k]
        sys.modules.update(saved)


def _stub_modules(real_jwt=None):
    ff = types.ModuleType("functions_framework")
    ff.http = lambda f: f
    ff.cloud_event = lambda f: f
    sys.modules["functions_framework"] = ff

    google = types.ModuleType("google")
    auth = types.ModuleType("google.auth")

    def no_auth(*a, **k):
        raise AssertionError("tests must not call google.auth")
    auth.default = no_auth
    transport = types.ModuleType("google.auth.transport")
    treq = types.ModuleType("google.auth.transport.requests")
    treq.AuthorizedSession = object
    google.auth = auth
    auth.jwt = real_jwt or _fake_jwt()
    sys.modules["google.auth.jwt"] = auth.jwt
    sys.modules.update({"google": google, "google.auth": auth, "google.auth.transport": transport,
                        "google.auth.transport.requests": treq})

    req = types.ModuleType("requests")

    class RequestException(Exception):
        pass

    def no_net(*a, **k):
        raise AssertionError("tests must not make HTTP requests")
    req.RequestException = RequestException
    req.get = no_net
    req.post = no_net
    sys.modules["requests"] = req


PAGE_KEY = "friend-token"   # the one key, in the one link everybody uses


class Caller(str):
    """The page key as one kind of caller sends it. Everybody has the same key: FRIEND and OWNER
    are equal as strings. They differ only in identity, which the test files' request helpers use
    (`key is OWNER`) to also sign that caller in with the owner's Google account."""


FRIEND, OWNER = Caller(PAGE_KEY), Caller(PAGE_KEY)


def load_main(real_jwt=None, **env):
    """main.py with every Google module stubbed. `real_jwt`: use this (real) google.auth.jwt instead."""
    _stub_modules(real_jwt)
    os.environ.update({"PROJECT": "test-project", "ZONE": "test-zone", "INSTANCE": "mc",
                       "START_TOKEN": PAGE_KEY,
                       "BUDGET_AMOUNT": "15", "MC_TYPE": "FORGE", "MC_VERSION": "1.20.1",
                       "GOOGLE_CLIENT_ID": CLIENT_ID, "OWNER_EMAILS": OWNER_EMAIL,
                       "MODERATOR_EMAILS": "", "OWNER_MINECRAFT_NAME": "",   # tests that want moderators pass MODERATOR_EMAILS
                       "PAGE_HOSTS": "page.example"})   # FakeRequest's default host; not on Cloud Run (no K_SERVICE)
    for k in ("BACKUP_URL", "LOGS_BUCKET", "EXPORT_BUCKET", "PAGE_SA", "DISK", "K_SERVICE", "STATE_BUCKET"):
        os.environ.pop(k, None)
    os.environ.update(env)
    if FUNCTIONS not in sys.path:
        sys.path.insert(0, FUNCTIONS)  # main.py imports its siblings (skin.py, backups.py)
    sys.modules.pop("main", None)
    spec = importlib.util.spec_from_file_location("main", os.path.join(ROOT, "functions", "main.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.time.sleep = lambda s: None
    mod._fetch_google_certs = lambda: dict(FAKE_CERTS)
    return mod


def load_agent():
    path = os.path.join(ROOT, "scripts", "mc-agent.py")
    spec = importlib.util.spec_from_file_location("mc_agent", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


HAVE_NUMPY = importlib.util.find_spec("numpy") is not None   # mc-map needs it; its tests skip without it
if os.environ.get("REQUIRE_NUMPY") and not HAVE_NUMPY:       # CI's renderer step: skipping there would hide everything
    raise RuntimeError("REQUIRE_NUMPY is set and numpy is not installed")


def load_map():
    """scripts/mc-map/mc-map.py as a module (needs numpy: guard with skipUnless(HAVE_NUMPY, ...))."""
    path = os.path.join(ROOT, "scripts", "mc-map", "mc-map.py")
    spec = importlib.util.spec_from_file_location("mc_map", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeCompute:
    """Just enough of the Compute API for main.py, keyed on the URL suffix."""

    def __init__(self, main, status="TERMINATED", items=None, labels=None, guest=None, stats=None, logs=None,
                 boot=None):
        self.main = main
        self.calls = []
        self.guest = guest
        self.stats = stats
        self.logs = logs
        self.boot = boot
        self.inst = {
            "status": status,
            "labels": labels or {},
            "labelFingerprint": "lf",
            "lastStartTimestamp": "2020-01-01T00:00:00+00:00",
            "scheduling": {"provisioningModel": "SPOT"},
            "networkInterfaces": [{"accessConfigs": [{"natIP": "203.0.113.7"}]}],
            "disks": [{"deviceName": "persistent-disk-0", "boot": True}, {"deviceName": "world"}],
            "metadata": {"fingerprint": "f0", "items": items if items is not None else [
                {"key": "startup-script", "value": "#!/bin/bash\necho hi"},
                {"key": "mc-defaults", "value": json.dumps(
                    {"world": "world", "difficulty": "hard",
                     "players": [{"name": "OwnerName", "op": True}, {"name": "Friend_1", "op": False}]})},
            ]},
        }

    def __call__(self, method, url, timeout=15, **kw):
        tail = url.split("/instances/mc", 1)[-1] if "/instances/mc" in url else url
        self.calls.append((method, tail, kw.get("json")))
        done = {"status": "DONE", "name": "op"}
        if method == "GET" and tail == "":
            return copy.deepcopy(self.inst)
        if tail.startswith("/getGuestAttributes"):
            # Explicit queryPath always: the real API returns no items when the parameter is left out.
            assert tail in ("/getGuestAttributes?queryPath=mc%2F", "/getGuestAttributes?queryPath="), tail
            vals = {("mc", "state"): self.guest, ("mc", "stats"): self.stats, ("mc", "boot"): self.boot,
                    ("other", "x"): "y"}
            if tail.endswith("queryPath="):
                vals["mclog", "tail"] = self.logs
            if all(v is None for k, v in vals.items() if k[0] != "other"):
                raise self.main.NotFound("none")
            return {"queryValue": {"items": [
                {"namespace": k[0], "key": k[1], "value": v if isinstance(v, str) else json.dumps(v)}
                for k, v in vals.items() if v is not None]}}
        if tail == "/setMetadata":
            body = kw["json"]
            assert body["fingerprint"] == self.inst["metadata"]["fingerprint"]
            self.inst["metadata"] = {"fingerprint": "f" + str(len(self.calls)), "items": body["items"]}
            return done
        if tail == "/setLabels":
            self.inst["labels"] = kw["json"]["labels"]
            return done
        if tail == "/start":
            self.inst["status"] = "PROVISIONING"
            return done
        if tail == "/stop":
            self.inst["status"] = "STOPPING"
            return done
        if tail == "/setScheduling":
            return done
        raise AssertionError(f"unexpected API call {method} {url}")

    def config(self):
        items = {i["key"]: i["value"] for i in self.inst["metadata"]["items"]}
        if "mc-config" not in items:
            return None
        # With a state bucket the page stamps its copy with the record's generation ("gen"); the settings are the rest.
        return {k: v for k, v in json.loads(items["mc-config"]).items() if k != "gen"}


class FakeGCSResponse:
    def __init__(self, status_code, body=b"", headers=None):
        self.status_code, self.content, self.headers = status_code, body, headers or {}
        self.text = body.decode("utf-8", "replace")

    def json(self):
        return json.loads(self.content)


class FakeGCS:
    """Just enough of the Cloud Storage JSON API for functions/state.py: one bucket with object
    versioning (every write is a new generation; earlier ones are kept) and ifGenerationMatch.
    `fail`: a status code every call answers with, to imitate an outage."""

    def __init__(self, bucket="mc-state-test"):
        self.bucket = bucket
        self.versions = {}   # name -> [(generation, bytes)], oldest first; the last is live
        self.calls = []
        self.fail = None
        self.gen = 1000

    def live(self, name):
        v = self.versions.get(name)
        return json.loads(v[-1][1]) if v else None

    def generation(self, name):
        v = self.versions.get(name)
        return v[-1][0] if v else 0

    def put(self, name, doc):
        """A write from outside the page (another instance, a hand edit, a rollback)."""
        self.gen += 1
        body = doc if isinstance(doc, bytes) else json.dumps(doc).encode()
        self.versions.setdefault(name, []).append((self.gen, body))
        return self.gen

    def __call__(self, method, url, params=None, data=None, headers=None, **kw):
        params = params or {}
        self.calls.append((method, url, dict(params)))
        if self.fail:
            return FakeGCSResponse(self.fail, b"{}")
        base = "https://storage.googleapis.com"
        if method == "GET":
            prefix = f"{base}/storage/v1/b/{self.bucket}/o/"
            assert url.startswith(prefix), url
            from urllib.parse import unquote
            name = unquote(url[len(prefix):])
            v = self.versions.get(name)
            if not v:
                return FakeGCSResponse(404, b"{}")
            assert params.get("alt") == "media", params
            return FakeGCSResponse(200, v[-1][1], {"x-goog-generation": str(v[-1][0])})
        if method == "POST":
            assert url == f"{base}/upload/storage/v1/b/{self.bucket}/o", url
            assert params.get("uploadType") == "media"
            name = params["name"]
            want = int(params["ifGenerationMatch"])   # the page never writes without one
            if want != self.generation(name):
                return FakeGCSResponse(412, b"{}")
            gen = self.put(name, bytes(data))
            return FakeGCSResponse(200, json.dumps({"name": name, "generation": str(gen)}).encode())
        raise AssertionError(f"unexpected GCS call {method} {url}")


class FakeRequest:
    def __init__(self, method, path, key=None, body=None, raw=None, headers=None, gtoken=None, args=None, cookies=None,
                 host="page.example"):
        self.method = method
        self.path = path
        self.args = args or {}   # the query string
        self.host = host
        self.headers = {**({"X-Key": key} if key else {}), **(headers or {})}
        # gtoken: the Google ID token, as the browser sends it once signed in (the one cookie, "s." + token)
        self.cookies = {**({"__session": "s." + gtoken} if gtoken else {}), **(cookies or {})}
        self._raw = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
        self.content_length = len(self._raw)

    def get_data(self, cache=True):
        return self._raw
