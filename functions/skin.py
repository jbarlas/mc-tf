"""Same-origin Minecraft skin proxy for the start page: ``POST /api/skin`` with
``{"name": "..."}`` (main.py routes it, behind the page key).

Security properties, in plain sentences:

* Which names it answers for is the caller's choice. On the live page it sits
  behind the page key and answers for ANY real account (``allowlist=None``): a
  skin is public data, and this way an answer says nothing about who is on the
  server's allowlist. Given a list, it answers only for those names; then a hit
  does confirm that the name is on the list (to whoever may call it), so pass a
  list only where that is acceptable, such as the local preview server.
* Every miss (bad name, not on the list, no such player, no skin, a default
  skin, an upstream failure, an image that fails validation) gets ONE response
  that is identical in status, headers and body.
* Misses are also held back to a common minimum duration (MISS_FLOOR_S plus a
  little jitter, measured from the start of the request). This narrows the
  timing channel; it does not eliminate it (a slow upstream can still push an
  allowlisted miss past the floor). Negative results are cached too, so a
  repeated probe sees the same floor-timed answer whichever case it is.
* Rate limits are applied before the name is even looked at: a per-IP token
  bucket (429 when exceeded). New upstream lookups are limited again, per
  address and across all callers (a generic miss when exceeded, so the cap
  reveals nothing). At most MAX_IN_FLIGHT requests are inside at once; more get
  an immediate 429. What remains: someone who holds the page key AND many
  addresses can still use up the global lookup cap, and then new names show the
  default character until it refills. Nothing else on the page is affected.
* Hits wait out the same floor as misses, so a fast answer does not reveal that
  a name was looked up recently by someone else.
* It is not an open proxy. Only three fixed https hosts are ever contacted,
  redirects are off, and image bytes come only from
  ``https://textures.minecraft.net/texture/<hash>``, a URL this module rebuilds
  itself from a validated hash rather than fetching whatever Mojang's JSON says.
* Upstream requests carry no cookies, no credentials and none of the caller's
  headers or key; responses are size-capped while reading.
* The upstream PNG is never passed through. It is parsed strictly (CRCs, fixed
  64x64 or 64x32 size, 8-bit, non-interlaced, bounded decompression), decoded,
  and a fresh minimal PNG is emitted with every ancillary chunk dropped.
* Usernames are never logged. State is in memory only and bounded in size.
"""

import base64
import binascii
import hashlib
import json
import logging
import os
import random
import re
import struct
import threading
import time
import zlib
from collections import OrderedDict
from urllib.parse import urlsplit

log = logging.getLogger(__name__)

MISS_FLOOR_S = 0.35
MISS_JITTER_S = 0.05
FETCH_TIMEOUT_S = 3
MAX_JSON_BYTES = 16384
MAX_PNG_BYTES = 16384

IP_RATE_PER_MIN = 12  # per-IP token bucket: refill per minute, and burst
IP_LOOKUPS_PER_MIN = 6  # of those, how many may be NEW upstream lookups: one address cannot use up the global cap
MAX_IN_FLIGHT = 4  # requests inside this module at once; the rest get an immediate 429, so held-back answers cannot fill the server
IP_TABLE_MAX = 2000
GLOBAL_LOOKUPS_PER_MIN = 30  # upstream lookups across all callers
CACHE_MAX = 200
TTL_HIT_S = 24 * 3600
TTL_NO_SKIN_S = 3600  # no such user / no skin / default skin / bad image
TTL_ERROR_S = 60  # upstream errors and timeouts

PROFILE_URL = "https://api.mojang.com/users/profiles/minecraft/"
SESSION_URL = "https://sessionserver.mojang.com/session/minecraft/profile/"
TEXTURE_HOST = "textures.minecraft.net"
ALLOWED_HOSTS = frozenset({"api.mojang.com", "sessionserver.mojang.com", TEXTURE_HOST})

_NAME_RE = re.compile(r"[A-Za-z0-9_]{3,16}")
_UUID_RE = re.compile(r"[0-9a-f]{32}")
_TEXTURE_PATH_RE = re.compile(r"/texture/([0-9a-f]{16,64})")

_PNG_SIG = b"\x89PNG\r\n\x1a\n"
_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}  # colour type -> bytes per pixel at 8 bit

_MISS = object()  # cache sentinel for "answer with the generic miss"
_MISS_HEADERS = {
    "Content-Type": "text/plain; charset=utf-8",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "private, max-age=300",
}
_MISS_BODY = b"not found\n"

_lock = threading.Lock()
_ip_buckets = OrderedDict()  # ip -> [tokens, last_refill]
_global_bucket = [float(GLOBAL_LOOKUPS_PER_MIN), None]
_ip_lookups = OrderedDict()  # ip -> [tokens, last_refill], for new upstream lookups
_in_flight = [0]
_cache = OrderedDict()  # lowercase name -> (expires, png bytes or _MISS)


class _NoSkin(Exception):
    """A definite negative: no user, no skin, default skin or unusable image."""


class _Upstream(Exception):
    """A transient failure talking to Mojang."""


def _load_default_digests():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "default_skins.sha256")
    digests = set()
    try:
        with open(path, encoding="ascii") as f:
            for line in f:
                line = line.split("#", 1)[0].strip().lower()
                if re.fullmatch(r"[0-9a-f]{64}", line):
                    digests.add(line)
    except (OSError, ValueError):
        pass
    return frozenset(digests)


_DEFAULT_SKIN_DIGESTS = _load_default_digests()


def _reset_state():
    """Forget all rate-limit and cache state (for tests)."""
    with _lock:
        _ip_buckets.clear()
        _ip_lookups.clear()
        _in_flight[0] = 0
        _cache.clear()
        _global_bucket[:] = [float(GLOBAL_LOOKUPS_PER_MIN), None]


# --- PNG -------------------------------------------------------------------


def _chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", binascii.crc32(kind + data))


def _unfilter(raw, height, rowbytes, bpp):
    """Undo PNG scanline filters; returns the bare pixel rows concatenated."""
    out = bytearray()
    prev = bytes(rowbytes)
    for y in range(height):
        start = y * (rowbytes + 1)
        ftype = raw[start]
        line = bytearray(raw[start + 1 : start + 1 + rowbytes])
        if ftype > 4:
            raise ValueError("bad filter type")
        if ftype:
            for x in range(rowbytes):
                a = line[x - bpp] if x >= bpp else 0
                b = prev[x]
                if ftype == 1:
                    pred = a
                elif ftype == 2:
                    pred = b
                elif ftype == 3:
                    pred = (a + b) >> 1
                else:  # Paeth
                    c = prev[x - bpp] if x >= bpp else 0
                    pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                    pred = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                line[x] = (line[x] + pred) & 0xFF
        out += line
        prev = line
    return bytes(out)


def _decode_png(data):
    """Strictly parse a skin PNG. Returns (ihdr_data, plte, trns, pixels).

    ``pixels`` is the unfiltered pixel data, row after row. Raises ValueError
    for anything that is not a plain 64x64 or 64x32 8-bit non-interlaced PNG.
    """
    if len(data) > MAX_PNG_BYTES or data[:8] != _PNG_SIG:
        raise ValueError("not a small PNG")
    pos, ihdr, plte, trns, idat, ended = 8, None, None, None, [], False
    while pos < len(data):
        if ended or pos + 12 > len(data):
            raise ValueError("bad chunk layout")
        length, kind = struct.unpack(">I4s", data[pos : pos + 8])
        if length > len(data) - pos - 12:
            raise ValueError("chunk overruns file")
        body = data[pos + 8 : pos + 8 + length]
        (crc,) = struct.unpack(">I", data[pos + 8 + length : pos + 12 + length])
        if crc != binascii.crc32(kind + body):
            raise ValueError("bad CRC")
        pos += 12 + length
        if (ihdr is None) != (kind == b"IHDR"):
            raise ValueError("IHDR must be the first chunk, once")
        if kind == b"IHDR":
            ihdr = body
        elif kind == b"PLTE":
            if plte is not None or idat:
                raise ValueError("misplaced PLTE")
            plte = body
        elif kind == b"tRNS":
            if trns is not None or idat:
                raise ValueError("misplaced tRNS")
            trns = body
        elif kind == b"IDAT":
            idat.append(body)
        elif kind == b"IEND":
            ended = True
        # Every other chunk is ancillary for our purposes and is dropped.
    if ihdr is None or len(ihdr) != 13 or not ended or not idat:
        raise ValueError("missing IHDR, IDAT or IEND")
    width, height, depth, ctype, comp, filt, interlace = struct.unpack(">IIBBBBB", ihdr)
    if width != 64 or height not in (64, 32) or depth != 8 or ctype not in _CHANNELS:
        raise ValueError("unsupported size or pixel format")
    if comp != 0 or filt != 0 or interlace != 0:
        raise ValueError("unsupported compression, filter or interlace")
    if ctype == 3:
        if not plte or len(plte) % 3 or len(plte) > 768:
            raise ValueError("bad PLTE")
        if trns is not None and len(trns) > len(plte) // 3:
            raise ValueError("bad tRNS")
    else:
        plte = trns = None  # optional/meaningless here; dropped on re-emit
    bpp = _CHANNELS[ctype]
    rowbytes = width * bpp
    expected = height * (1 + rowbytes)
    # Bounded inflate: never produce more than one byte past the exact size.
    inflater = zlib.decompressobj()
    try:
        raw = inflater.decompress(b"".join(idat), expected + 1)
    except zlib.error as e:
        raise ValueError("bad IDAT stream") from e
    if len(raw) != expected or not inflater.eof or inflater.unused_data:
        raise ValueError("IDAT does not decode to exactly the image size")
    pixels = _unfilter(raw, height, rowbytes, bpp)
    if ctype == 3 and max(pixels) >= len(plte) // 3:
        raise ValueError("palette index out of range")
    return ihdr, plte, trns, pixels


def _emit_png(ihdr, plte, trns, pixels):
    """Build a fresh minimal PNG (filter 0 on every row) from decoded parts."""
    height, ctype = struct.unpack(">I", ihdr[4:8])[0], ihdr[9]
    rowbytes = 64 * _CHANNELS[ctype]
    raw = b"".join(b"\x00" + pixels[y * rowbytes : (y + 1) * rowbytes] for y in range(height))
    out = _PNG_SIG + _chunk(b"IHDR", ihdr)
    if ctype == 3:
        out += _chunk(b"PLTE", plte)
        if trns:
            out += _chunk(b"tRNS", trns)
    return out + _chunk(b"IDAT", zlib.compress(raw, 9)) + _chunk(b"IEND", b"")


def _digest(ihdr, plte, trns, pixels):
    """SHA-256 over size + canonical RGBA pixels (RGB zeroed where alpha is 0)."""
    ctype = ihdr[9]
    rgba = bytearray()
    step = _CHANNELS[ctype]
    for i in range(0, len(pixels), step):
        p = pixels[i : i + step]
        if ctype == 6:
            px = bytes(p)
        elif ctype == 2:
            px = bytes(p) + b"\xff"
        elif ctype == 0:
            px = bytes((p[0], p[0], p[0], 255))
        elif ctype == 4:
            px = bytes((p[0], p[0], p[0], p[1]))
        else:
            alpha = trns[p[0]] if trns and p[0] < len(trns) else 255
            px = plte[p[0] * 3 : p[0] * 3 + 3] + bytes((alpha,))
        rgba += px if px[3] else b"\x00\x00\x00\x00"
    return hashlib.sha256(ihdr[:8] + bytes(rgba)).hexdigest()


def sanitise_png(png_bytes):
    """Validate a skin PNG and return a freshly re-encoded copy, or raise ValueError."""
    return _emit_png(*_decode_png(png_bytes))


def pixel_digest(png_bytes):
    """Hex SHA-256 identifying a skin's pixels, for ``default_skins.sha256``.

    Independent of how the PNG was compressed, filtered or colour-typed.
    Raises ValueError if the bytes are not an acceptable skin PNG.
    """
    return _digest(*_decode_png(png_bytes))


# --- Upstream ----------------------------------------------------------------


def _default_fetch(url, timeout, max_bytes):
    """One plain https GET with the standard library: verified TLS, no redirects,
    no proxies, no cookies, no credentials, and at most max_bytes + 1 bytes read."""
    import http.client  # imported here so tests need no network stack
    import ssl

    parts = urlsplit(url)
    conn = http.client.HTTPSConnection(parts.netloc, timeout=timeout, context=ssl.create_default_context())
    try:
        conn.request(
            "GET",
            parts.path,
            headers={"User-Agent": "skin-proxy/1.0", "Accept": "*/*", "Accept-Encoding": "identity", "Connection": "close"},
        )
        resp = conn.getresponse()
        return resp.status, resp.read(max_bytes + 1)
    finally:
        conn.close()


def _get(fetch, url, max_bytes, missing=()):
    """Fetch one pinned https URL; 200 with a bounded body or an exception."""
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc not in ALLOWED_HOSTS:
        raise _Upstream("host not allowed")
    try:
        status, body = fetch(url, FETCH_TIMEOUT_S, max_bytes)
    except Exception as e:  # timeouts, DNS, TLS, anything
        raise _Upstream(type(e).__name__) from None
    if status in missing:
        raise _NoSkin("upstream says none")
    if status != 200 or not isinstance(body, (bytes, bytearray)):
        raise _Upstream(f"status {status}")  # includes 3xx: redirects are never followed
    if len(body) > max_bytes:
        raise (_NoSkin if url.startswith(f"https://{TEXTURE_HOST}/") else _Upstream)("too large")
    return bytes(body)


def _texture_url(given):
    """Rebuild the canonical https texture URL from Mojang's, or raise _NoSkin."""
    # urlsplit silently strips tabs and newlines, so refuse odd characters first.
    if not isinstance(given, str) or not re.fullmatch(r"[\x21-\x7e]{1,200}", given):
        raise _NoSkin("no skin url")
    try:
        parts = urlsplit(given)
    except ValueError:
        raise _NoSkin("bad skin url") from None
    match = _TEXTURE_PATH_RE.fullmatch(parts.path)
    # netloc (not hostname) so userinfo and ports are rejected too.
    if parts.scheme not in ("http", "https") or parts.netloc != TEXTURE_HOST or not match:
        raise _NoSkin("bad skin url")
    if parts.query or parts.fragment:
        raise _NoSkin("bad skin url")
    return f"https://{TEXTURE_HOST}/texture/{match.group(1)}"


def _lookup(name, fetch):
    """Username -> sanitised PNG bytes. Raises _NoSkin or _Upstream."""
    try:
        profile = json.loads(_get(fetch, PROFILE_URL + name, MAX_JSON_BYTES, missing=(204, 404)))
        uuid = profile["id"]
        if not isinstance(uuid, str) or not _UUID_RE.fullmatch(uuid):
            raise ValueError("bad uuid")
        session = json.loads(_get(fetch, SESSION_URL + uuid, MAX_JSON_BYTES, missing=(204, 404)))
        value = next(p["value"] for p in session["properties"] if p.get("name") == "textures")
        textures = json.loads(base64.b64decode(value, validate=True))["textures"]
    except (ValueError, KeyError, TypeError, AttributeError, StopIteration):
        raise _Upstream("unexpected profile data") from None
    skin = textures.get("SKIN") if isinstance(textures, dict) else None
    if not isinstance(skin, dict):
        raise _NoSkin("no skin")
    png = _get(fetch, _texture_url(skin.get("url")), MAX_PNG_BYTES)
    try:
        decoded = _decode_png(png)
    except ValueError:
        raise _NoSkin("bad image") from None
    if _digest(*decoded) in _DEFAULT_SKIN_DIGESTS:
        raise _NoSkin("default skin")
    return _emit_png(*decoded)


# --- Rate limiting, cache, entry point -----------------------------------------


def _take(bucket, capacity, t):
    """Token bucket refilled at ``capacity`` per minute. True if a token was taken."""
    if bucket[1] is not None:
        bucket[0] = min(capacity, bucket[0] + (t - bucket[1]) * capacity / 60.0)
    bucket[1] = t
    if bucket[0] >= 1:
        bucket[0] -= 1
        return True
    return False


def _floor(start, now, sleep):
    """Hold any answer back to the common minimum duration, measured from ``start``."""
    wait = MISS_FLOOR_S + random.uniform(0, MISS_JITTER_S) - (now() - start)
    if wait > 0:
        sleep(wait)


def _miss(start, now, sleep):
    """The one generic miss, returned no sooner than the floor after ``start``."""
    _floor(start, now, sleep)
    return 404, dict(_MISS_HEADERS), _MISS_BODY


def _hit(png):
    return 200, {
        "Content-Type": "image/png",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, max-age=86400",
        "Content-Disposition": 'inline; filename="skin.png"',
        "Cross-Origin-Resource-Policy": "same-origin",
        "Content-Length": str(len(png)),
    }, png


def handle_skin(name, client_ip, allowlist, *, fetch=None, now=time.monotonic, sleep=time.sleep):
    """Answer one skin request. Returns ``(status, headers, body_bytes)``.

    ``allowlist=None`` answers for any real account; a list restricts it to those names.
    ``client_ip`` must be an address the caller cannot choose (see main.py).
    A hit is always ``Content-Type: image/png`` exactly; the page checks for that.
    """
    ip = str(client_ip or "?")[:64]
    with _lock:
        busy = _in_flight[0] >= MAX_IN_FLIGHT
        if not busy:
            _in_flight[0] += 1
    if busy:  # answered at once, not held back, so waiting requests cannot pile up
        return 429, {
            "Content-Type": "text/plain; charset=utf-8",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
            "Retry-After": "1",
        }, b"slow down\n"
    try:
        return _handle(name, ip, allowlist, fetch, now, sleep)
    finally:
        with _lock:
            _in_flight[0] -= 1


def _handle(name, ip, allowlist, fetch, now, sleep):
    start = now()
    with _lock:
        bucket = _ip_buckets.setdefault(ip, [float(IP_RATE_PER_MIN), None])
        _ip_buckets.move_to_end(ip)
        while len(_ip_buckets) > IP_TABLE_MAX:
            _ip_buckets.popitem(last=False)
        allowed = _take(bucket, IP_RATE_PER_MIN, start)
        retry_after = max(1, int((1 - bucket[0]) * 60.0 / IP_RATE_PER_MIN + 0.999))
    if not allowed:  # decided before the name is looked at, so it reveals nothing
        return 429, {
            "Content-Type": "text/plain; charset=utf-8",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
            "Retry-After": str(retry_after),
        }, b"slow down\n"

    if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
        return _miss(start, now, sleep)
    key = name.lower()
    if allowlist is not None and key not in {str(n).lower() for n in allowlist}:
        return _miss(start, now, sleep)

    with _lock:
        cached = _cache.get(key)
        result = cached[1] if cached and cached[0] > start else None
        # Global cap on upstream work; over it we answer the generic miss
        # (uncached, so the name works again once the cap refills).
        capped = False
        if result is None:  # a new upstream lookup: this address's share first, then the global cap
            mine = _ip_lookups.setdefault(ip, [float(IP_LOOKUPS_PER_MIN), None])
            _ip_lookups.move_to_end(ip)
            while len(_ip_lookups) > IP_TABLE_MAX:
                _ip_lookups.popitem(last=False)
            capped = not _take(mine, IP_LOOKUPS_PER_MIN, start) or not _take(_global_bucket, GLOBAL_LOOKUPS_PER_MIN, start)
    if capped:
        return _miss(start, now, sleep)
    if result is None:
        try:
            result, ttl = _lookup(key, fetch or _default_fetch), TTL_HIT_S
        except _NoSkin:
            result, ttl = _MISS, TTL_NO_SKIN_S
        except _Upstream as e:
            log.warning("skin lookup failed upstream: %s", e)  # never the username
            result, ttl = _MISS, TTL_ERROR_S
        with _lock:
            _cache[key] = (now() + ttl, result)
            _cache.move_to_end(key)
            while len(_cache) > CACHE_MAX:
                _cache.popitem(last=False)
    if result is _MISS:
        return _miss(start, now, sleep)
    # Hits wait out the same floor. Otherwise a quick answer would show that someone
    # else had looked this name up recently (it was already in memory).
    _floor(start, now, sleep)
    return _hit(result)
