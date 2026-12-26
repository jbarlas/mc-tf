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
    for k in ("BACKUP_URL", "LOGS_BUCKET", "EXPORT_BUCKET", "PAGE_SA", "DISK", "K_SERVICE", "STATE_BUCKET", "CHAT_DATABASE", "CHAT_API_KEY"):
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
                 boot=None, firestore=None):
        self.main = main
        self.firestore = firestore   # a FakeFirestore: answers the web chat's calls (none are expected without one)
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
        if self.firestore is not None and url.startswith(FIRESTORE):
            return self.firestore(method, url, timeout, **kw)
        tail = url.split("/instances/mc", 1)[-1] if "/instances/mc" in url else url
        self.calls.append((method, tail, kw.get("json")))
        if self.firestore is not None and method == "POST" and url.endswith(":signBlob"):
            # IAM signBlob (main.sign_blob), for the chat token: not a real signature, just recognisable.
            return {"signedBlob": base64.b64encode(b"signed:" + base64.b64decode(kw["json"]["payload"])[-16:]).decode()}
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


FIRESTORE = "https://firestore.googleapis.com/v1/"


class FakeFirestore:
    """Just enough of Firestore's REST API for functions/chat.py: an in-memory document store.

    Attach it to a FakeCompute, which passes every firestore.googleapis.com call on:

        fs = FakeFirestore(main)
        main._api = FakeCompute(main, status="RUNNING", firestore=fs)   # also answers IAM signBlob
        fs.set_session("abcd1234")
        fs.add_line("chat", "TamsinBee", "hello")          # n and t are filled in; returns the fields
        fs.outs()                                          # the web messages waiting for the agent

    Or use it alone: `main._api = fs` (it is callable like main._api). Documents are kept as
    the REST API returns them: fs.docs = {"meta/current": {"sid": {"stringValue": ...}}, ...};
    put() stores anything, however malformed. fs.fail: True makes every call fail like an HTTP
    503 (main.ComputeError), an exception instance is raised as it is, and a function is asked
    (method, path) for either. fs.calls lists (method, path, timeout) of every call; fs.queries
    the structuredQuery of every runQuery, and fs.read counts the documents returned (what
    Firestore bills)."""

    def __init__(self, main, project="test-project", database="mc-chat"):
        self.main = main
        self.root = f"projects/{project}/databases/{database}/documents"
        self.docs = {}       # path under the root -> REST fields
        self.times = {}      # path -> updateTime
        self.calls = []
        self.queries = []
        self.commits = []    # the body of every commit
        self.read = 0
        self.fail = None
        self.sid = ""
        self._clock = 0

    # -- for the tests and the preview server ------------------------------------------------

    @staticmethod
    def encode(fields):
        """{"n": 1, "who": "x"} -> REST fields (int, str; a key ending in "At": unix seconds -> timestamp)."""
        import time
        out = {}
        for k, v in fields.items():
            if k.endswith("At"):
                out[k] = {"timestampValue": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(v))}
            else:
                out[k] = {"integerValue": str(v)} if isinstance(v, int) and not isinstance(v, bool) else {"stringValue": v}
        return out

    @staticmethod
    def decode(fields):
        out = {}
        for k, v in fields.items():
            if "integerValue" in v:
                out[k] = int(v["integerValue"])
            else:
                out[k] = next(iter(v.values()))
        return out

    def put(self, path, fields, raw=False):
        """Store a document at `path` (e.g. "sessions/abcd1234/lines/0000000001"). raw: `fields` is
        already in REST form (to plant a hostile document)."""
        self._clock += 1
        self.docs[path] = copy.deepcopy(fields) if raw else self.encode(fields)
        self.times[path] = f"2026-01-01T00:00:{self._clock % 60:02d}.{self._clock:06d}Z"

    def set_session(self, sid, at=None):
        """meta/current: the running session ("" = the server is stopped)."""
        import time
        self.sid = sid
        self.put("meta/current", {"sid": sid, "at": int(time.time()) if at is None else at})

    def add_line(self, k, who, text="", n=None, t=None, sid=None, **more):
        """Append a line to the session as the agent would (k: chat|join|leave|death|adv|web|sys;
        a web line wants id="<16 hex>"; a sys line, what the server itself announced, has
        who=""). Keeps the newest 200. Returns the fields."""
        import time
        sid = self.sid if sid is None else sid
        if n is None:
            n = max([d["n"] for d in self.lines(sid)] or [0]) + 1
        ms = int(time.time() * 1000) if t is None else t
        fields = {"n": n, "t": ms, "k": k, "who": who, "text": text, "expireAt": ms // 1000 + 86400, **more}
        self.put(f"sessions/{sid}/lines/{n:010d}", fields)
        self.docs.pop(f"sessions/{sid}/lines/{n - 200:010d}", None)
        return fields

    def _under(self, prefix):
        return [(p, f) for p, f in sorted(self.docs.items()) if p.startswith(prefix) and "/" not in p[len(prefix):]]

    def lines(self, sid=None):
        """The session's lines, decoded, oldest first."""
        return [self.decode(f) for _, f in self._under(f"sessions/{self.sid if sid is None else sid}/lines/")]

    def outs(self, sid=None):
        """The web messages the page wrote and the agent hasn't taken, decoded, in the order written."""
        got = self._under(f"sessions/{self.sid if sid is None else sid}/out/")
        return [self.decode(f) for _, f in sorted(got, key=lambda pf: self.times[pf[0]])]

    def take_out(self, sid=None):
        """What the agent does with each waiting message: delete it and write its web line. Returns the lines."""
        sid = self.sid if sid is None else sid
        made = []
        for out in self.outs(sid):
            del self.docs[f"sessions/{sid}/out/{out['id']}"]
            made.append(self.add_line("web", out["name"], out["text"], sid=sid, id=out["id"]))
        return made

    # -- the REST API ------------------------------------------------------------------------

    def _doc(self, path):
        return {"name": f"{self.root}/{path}", "fields": copy.deepcopy(self.docs[path]),
                "createTime": self.times[path], "updateTime": self.times[path]}

    def __call__(self, method, url, timeout=15, **kw):
        base = FIRESTORE + self.root
        assert url.startswith(base), f"unexpected Firestore address {url}"
        path = url[len(base):]
        self.calls.append((method, path, timeout))
        fail = self.fail(method, path) if callable(self.fail) else self.fail
        if isinstance(fail, BaseException):
            raise fail
        if fail:
            raise self.main.ComputeError(f"{method} {path}: HTTP 503: unavailable")
        body = kw.get("json") or {}
        if method == "GET":
            if path.lstrip("/") not in self.docs:
                raise self.main.NotFound(f"GET {path}: HTTP 404")
            self.read += 1
            return self._doc(path.lstrip("/"))
        if method == "POST" and path.endswith(":runQuery"):
            q = body["structuredQuery"]
            self.queries.append(q)
            assert set(q) <= {"from", "where", "orderBy", "limit", "select"}, q
            (source,) = q["from"]
            rows = self._under(f"{path[1:-len(':runQuery')]}/{source['collectionId']}/")
            if "where" in q:   # the one filter chat.py uses: an integer field greater than a value
                f = q["where"]["fieldFilter"]
                assert f["op"] == "GREATER_THAN" and set(f["value"]) == {"integerValue"}, q
                rows = [r for r in rows if str(r[1].get(f["field"]["fieldPath"], {}).get("integerValue", "")).isdigit()
                        and int(r[1][f["field"]["fieldPath"]]["integerValue"]) > int(f["value"]["integerValue"])]
            for order in q.get("orderBy", []):
                field = order["field"]["fieldPath"]
                # As Firestore does: a document without the field isn't in an ordered result at all.
                rows = [r for r in rows if str(r[1].get(field, {}).get("integerValue", "")).isdigit()]
                rows.sort(key=lambda r: int(r[1][field]["integerValue"]), reverse=order.get("direction") == "DESCENDING")
            docs = [self._doc(p) for p, _ in rows[:q.get("limit", 10**6)]]
            if "select" in q:
                assert q["select"] == {"fields": [{"fieldPath": "__name__"}]}, q
                docs = [{k: v for k, v in d.items() if k != "fields"} for d in docs]
            self.read += max(1, len(docs))   # an empty answer is billed as one read
            return [{"document": d, "readTime": "2026-01-01T00:00:00Z"} for d in docs] or [{"readTime": "2026-01-01T00:00:00Z"}]
        if method == "POST" and path == ":commit":
            self.commits.append(copy.deepcopy(body))
            todo = []
            for w in body["writes"]:   # all or nothing: check every write before doing any
                assert set(w) <= {"update", "delete", "currentDocument"} and ("update" in w) != ("delete" in w), w
                name = w["update"]["name"] if "update" in w else w["delete"]
                assert name.startswith(self.root + "/"), name
                p, pre = name[len(self.root) + 1:], w.get("currentDocument") or {}
                if ("exists" in pre and pre["exists"] != (p in self.docs)) or \
                        ("updateTime" in pre and pre["updateTime"] != self.times.get(p)):
                    raise self.main.ComputeError(f"POST :commit: HTTP {409 if pre.get('exists') is False else 400}: precondition failed")
                todo.append((p, w.get("update")))
            for p, update in todo:
                if update is None:
                    self.docs.pop(p, None)
                    self.times.pop(p, None)
                else:
                    self.put(p, update["fields"], raw=True)
            if "meta/current" in self.docs:
                self.sid = self.decode(self.docs["meta/current"]).get("sid", "")
            return {"writeResults": [{} for _ in todo], "commitTime": "2026-01-01T00:00:00Z"}
        raise AssertionError(f"unexpected Firestore call {method} {path}")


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
