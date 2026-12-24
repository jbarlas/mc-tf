"""Test helpers: import functions/main.py and scripts/mc-agent.py with every
Google/GCP dependency stubbed, so tests never touch credentials or the network
(other than a local fake Minecraft server on 127.0.0.1)."""

import copy
import importlib.util
import json
import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _stub_modules():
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
    sys.modules.update({"google": google, "google.auth": auth, "google.auth.transport": transport,
                        "google.auth.transport.requests": treq})

    req = types.ModuleType("requests")

    class RequestException(Exception):
        pass

    def no_net(*a, **k):
        raise AssertionError("tests must not make HTTP requests")
    req.RequestException = RequestException
    req.get = no_net
    sys.modules["requests"] = req


def load_main(**env):
    _stub_modules()
    os.environ.update({"PROJECT": "test-project", "ZONE": "test-zone", "INSTANCE": "mc",
                       "START_TOKEN": "friend-token", "OWNER_TOKEN": "owner-token",
                       "BUDGET_AMOUNT": "15", "MC_TYPE": "FORGE", "MC_VERSION": "1.20.1"})
    os.environ.update(env)
    functions_dir = os.path.join(ROOT, "functions")
    if functions_dir not in sys.path:
        sys.path.insert(0, functions_dir)  # main.py imports skin.py from beside it
    sys.modules.pop("main", None)
    spec = importlib.util.spec_from_file_location("main", os.path.join(ROOT, "functions", "main.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.time.sleep = lambda s: None
    return mod


def load_agent():
    path = os.path.join(ROOT, "scripts", "mc-agent.py")
    spec = importlib.util.spec_from_file_location("mc_agent", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeCompute:
    """Just enough of the Compute API for main.py, keyed on the URL suffix."""

    def __init__(self, main, status="TERMINATED", items=None, labels=None, guest=None, stats=None):
        self.main = main
        self.calls = []
        self.guest = guest
        self.stats = stats
        self.inst = {
            "status": status,
            "labels": labels or {},
            "labelFingerprint": "lf",
            "lastStartTimestamp": "2020-01-01T00:00:00+00:00",
            "scheduling": {"provisioningModel": "SPOT"},
            "networkInterfaces": [{"accessConfigs": [{"natIP": "203.0.113.7"}]}],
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
            assert tail == "/getGuestAttributes?queryPath=mc%2F", tail
            if self.guest is None and self.stats is None:
                raise self.main.NotFound("none")
            vals = {"state": self.guest, "stats": self.stats}
            return {"queryPath": "mc/", "queryValue": {"items": [
                {"namespace": "mc", "key": k, "value": v if isinstance(v, str) else json.dumps(v)}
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
        return json.loads(items["mc-config"]) if "mc-config" in items else None


class FakeRequest:
    def __init__(self, method, path, key=None, body=None, raw=None, headers=None):
        self.method = method
        self.path = path
        self.headers = {**({"X-Key": key} if key else {}), **(headers or {})}
        self._raw = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
        self.content_length = len(self._raw)

    def get_data(self, cache=True):
        return self._raw
