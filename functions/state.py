"""The page's own records in the state bucket (state.tf): the system of record for the
owner's settings.

* ``settings.json``: what the VM's ``mc-config`` metadata key used to be the only copy of
  (worlds, the current world, players and ops, the delete queue, ``rev``). The page pushes
  an exact copy into ``mc-config`` for the VM agent, which reads metadata as before: the
  metadata key is the transport, this object is the record.
* ``roles.json``: the moderators the owner added on the page, and their history. Never
  copied to the VM (it doesn't need them, and anything in metadata can be read from
  inside the VM). A separate object, so rolling the settings back to an earlier version
  can never bring back a moderator the owner removed, and a role change never conflicts
  with a world change.

Every write is conditional on the generation that was read (``ifGenerationMatch``;
0 means "only if there is none yet"), Cloud Storage's version of the metadata
fingerprint: a write based on an old copy fails instead of overwriting. The bucket keeps
earlier versions (object versioning), so a bad change can be rolled back
(docs/OPERATIONS.md, "Rolling settings back").

Only the page reads or writes these objects. Nothing here trusts what it reads: the
caller validates every document again (main.py: effective_config, parse_roles).
"""

import json
import threading
import time
from urllib.parse import quote

GCS_URL = "https://storage.googleapis.com"
MAX_BYTES = 256 * 1024   # far more than 20 worlds and 100 players need; anything bigger isn't ours


class Conflict(Exception):
    """The object changed since it was read (HTTP 412): nothing was written."""


class Unavailable(Exception):
    """The object couldn't be read or written (or isn't a document of ours)."""


class Store:
    """One bucket. `request(method, url, **kw)` returns a requests-style response
    (status_code, headers, content, json()); main.py gives it the page's own credentials."""

    def __init__(self, bucket, request):
        self.bucket = bucket
        self.request = request

    def _url(self, name, upload=False):
        if upload:
            return f"{GCS_URL}/upload/storage/v1/b/{self.bucket}/o"
        return f"{GCS_URL}/storage/v1/b/{self.bucket}/o/{quote(name, safe='')}"

    def _call(self, method, url, **kw):
        try:
            return self.request(method, url, **kw)
        except Exception as exc:  # noqa: BLE001 - a network error is "can't read it", never a crash
            raise Unavailable(f"{method} {url.rsplit('/', 1)[-1]}: {type(exc).__name__}") from None

    def read(self, name):
        """(text, generation) of the live version, or (None, 0) if there is none."""
        resp = self._call("GET", self._url(name), params={"alt": "media"})
        if resp.status_code == 404:
            return None, 0
        if resp.status_code >= 400:
            raise Unavailable(f"GET {name}: HTTP {resp.status_code}")
        gen = _generation((resp.headers or {}).get("x-goog-generation"))
        if gen is None:   # every download carries it; if not, ask for it and read that version
            meta = self._call("GET", self._url(name), params={"fields": "generation"})
            if meta.status_code >= 400:
                raise Unavailable(f"GET {name} (generation): HTTP {meta.status_code}")
            gen = _generation(meta.json().get("generation"))
            resp = self._call("GET", self._url(name), params={"alt": "media", "ifGenerationMatch": str(gen)})
            if resp.status_code >= 400 or gen is None:
                raise Unavailable(f"GET {name}: HTTP {resp.status_code}")
        body = resp.content or b""
        if len(body) > MAX_BYTES:
            raise Unavailable(f"GET {name}: {len(body)} bytes")
        try:
            return body.decode("utf-8"), gen
        except UnicodeDecodeError:
            raise Unavailable(f"GET {name}: not UTF-8") from None

    def write(self, name, doc, generation):
        """Write `doc` (JSON) only if the live generation is still `generation` (0: none yet).
        Returns the new generation. Raises Conflict (nothing written) or Unavailable."""
        body = json.dumps(doc, separators=(",", ":"), sort_keys=True).encode()
        resp = self._call("POST", self._url(name, upload=True),
                          params={"uploadType": "media", "name": name, "ifGenerationMatch": str(int(generation))},
                          data=body, headers={"Content-Type": "application/json"})
        if resp.status_code == 412:
            raise Conflict(name)
        if resp.status_code >= 400:
            raise Unavailable(f"POST {name}: HTTP {resp.status_code}")
        gen = _generation(resp.json().get("generation"))
        if gen is None:
            raise Unavailable(f"POST {name}: no generation in the answer")
        return gen


def _generation(v):
    try:
        g = int(v)
    except (TypeError, ValueError):
        return None
    return g if g > 0 else None


class Record:
    """One object, read through a short cache: the status poll reads it every few seconds,
    and the page is its only writer (one Cloud Run instance), so a cached copy is normally
    the live one. A write never trusts the cache blindly: it is conditional on the
    generation the cached copy came from."""

    def __init__(self, store, name, ttl):
        self.store, self.name, self.ttl = store, name, ttl
        self._lock = threading.Lock()
        self._cached = None   # (text or None, generation, read at)

    def get(self, fresh=False):
        """(text or None, generation). Raises Unavailable."""
        with self._lock:
            c = self._cached
            if c is not None and not fresh and time.time() - c[2] < self.ttl:
                return c[0], c[1]
        started = time.time()
        text, gen = self.store.read(self.name)
        with self._lock:
            if self._cached is None or self._cached[2] <= started or self._cached[1] < gen:
                self._cached = (text, gen, started)
            return self._cached[0], self._cached[1]

    def put(self, doc, generation):
        """Write `doc` over `generation` (0: create). Returns the new generation."""
        try:
            gen = self.store.write(self.name, doc, generation)
        except Conflict:
            self.forget()
            raise
        text = json.dumps(doc, separators=(",", ":"), sort_keys=True)
        with self._lock:
            self._cached = (text, gen, time.time())
        return gen

    def forget(self):
        with self._lock:
            self._cached = None
