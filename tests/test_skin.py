"""Offline tests for skin.py: fake Mojang, fake clock, PNGs built by hand."""

import base64
import binascii
import json
import logging
import os
import struct
import sys
import unittest
import zlib
from urllib.parse import urlsplit

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "functions"))

import skin  # noqa: E402

logging.disable(logging.CRITICAL)

UUID = "0123456789abcdef0123456789abcdef"
TEX_HASH = "ab" * 32
MISS = (404, skin._MISS_HEADERS, b"not found\n")


def chunk(kind, data, bad_crc=False):
    crc = binascii.crc32(kind + data) ^ (1 if bad_crc else 0)
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", crc)


def make_png(width=64, height=64, ctype=6, *, interlace=0, filters=(0,), extra=b"",
             plte=None, trns=None, raw=None, bad_crc=False, depth=8):
    """A PNG with a deterministic pattern; scanline filter types cycle over ``filters``."""
    bpp = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype]
    if raw is None:
        raw = b""
        for y in range(height):
            row = bytes(((x * 7 + y * 13) % 8 if ctype == 3 else (x * 7 + y * 13) % 256)
                        for x in range(width * bpp))
            raw += bytes([filters[y % len(filters)]]) + row
    out = skin._PNG_SIG + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, depth, ctype, 0, 0, interlace))
    out += extra
    if plte is not None:
        out += chunk(b"PLTE", plte)
    if trns is not None:
        out += chunk(b"tRNS", trns)
    half = zlib.compress(raw)
    out += chunk(b"IDAT", half[:20]) + chunk(b"IDAT", half[20:], bad_crc=bad_crc)  # split IDAT
    return out + chunk(b"IEND", b"")


def chunk_kinds(png):
    kinds, pos = [], 8
    while pos < len(png):
        length, kind = struct.unpack(">I4s", png[pos:pos + 8])
        kinds.append(kind)
        pos += 12 + length
    return kinds


class Clock:
    def __init__(self, sleeping_advances=True):
        self.t, self.slept, self.advances = 1000.0, [], sleeping_advances

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.slept.append(seconds)
        if self.advances:
            self.t += seconds


class FakeMojang:
    """fetch() stand-in. ``players`` maps lowercase name -> PNG bytes, or a dict of overrides."""

    def __init__(self, players):
        self.players, self.calls = players, []

    def __call__(self, url, timeout, max_bytes):
        self.calls.append(url)
        assert timeout == skin.FETCH_TIMEOUT_S
        parts = urlsplit(url)
        if parts.netloc == "api.mojang.com":
            name = parts.path.rsplit("/", 1)[1]
            if name not in self.players:
                return 404, b'{"errorMessage":"Couldn\'t find any profile with name"}'
            return 200, json.dumps({"id": UUID, "name": name}).encode()
        entry = next(iter(self.players.values()))
        entry = entry if isinstance(entry, dict) else {"png": entry}
        if parts.netloc == "sessionserver.mojang.com":
            if "session_status" in entry:
                return entry["session_status"], b""
            textures = {}
            if not entry.get("no_skin"):
                textures["SKIN"] = {"url": entry.get("url", f"http://textures.minecraft.net/texture/{TEX_HASH}")}
            value = base64.b64encode(json.dumps({"profileId": UUID, "textures": textures}).encode()).decode()
            return 200, json.dumps({"id": UUID, "properties": [{"name": "textures", "value": value}]}).encode()
        if "texture_status" in entry:
            return entry["texture_status"], b""
        return 200, entry["png"][: max_bytes + 1]


class SkinTest(unittest.TestCase):
    def setUp(self):
        skin._reset_state()
        self.clock = Clock()
        self.addCleanup(setattr, skin, "_DEFAULT_SKIN_DIGESTS", skin._DEFAULT_SKIN_DIGESTS)
        self.ip = 0

    def call(self, name, fetch, allow=("Alice", "bob_2"), ip=None, clock=None):
        if ip is None:  # a fresh IP per call unless the test is about rate limits
            self.ip += 1
            ip = f"10.0.{self.ip // 250}.{self.ip % 250}"
        clock = clock or self.clock
        return skin.handle_skin(name, ip, allow, fetch=fetch, now=clock.now, sleep=clock.sleep)

    def assertMiss(self, result):
        self.assertEqual(result, MISS)

    # --- misses are all the same -------------------------------------------

    def test_invalid_names(self):
        fetch = FakeMojang({})
        for name in ["", "ab", "a" * 17, "has space", "dash-ed", "a/../b", "alice\n", "ünïcode", None, 5,
                     "alice?x=1", "alice%00"]:
            self.assertMiss(self.call(name, fetch, allow=[name, "alice"]))
        self.assertEqual(fetch.calls, [])

    def test_all_miss_reasons_are_byte_identical(self):
        good = make_png()
        cases = {
            "not allowlisted": ("mallory", FakeMojang({"mallory": good})),
            "unknown user": ("alice", FakeMojang({})),
            "no SKIN": ("alice", FakeMojang({"alice": {"no_skin": True}})),
            "session 204": ("alice", FakeMojang({"alice": {"session_status": 204}})),
            "upstream 500": ("alice", FakeMojang({"alice": {"session_status": 500}})),
            "redirect": ("alice", FakeMojang({"alice": {"texture_status": 302}})),
            "oversized": ("alice", FakeMojang({"alice": make_png(extra=chunk(b"tEXt", b"k\0" + b"x" * 17000))})),
            "wrong size": ("alice", FakeMojang({"alice": make_png(128, 128)})),
            "64x48": ("alice", FakeMojang({"alice": make_png(64, 48)})),
            "16 bit": ("alice", FakeMojang({"alice": make_png(depth=16)})),
            "bad CRC": ("alice", FakeMojang({"alice": make_png(bad_crc=True)})),
            "interlaced": ("alice", FakeMojang({"alice": make_png(interlace=1)})),
            "zip bomb": ("alice", FakeMojang({"alice": make_png(raw=b"\0" * 5_000_000)})),
            "short IDAT": ("alice", FakeMojang({"alice": make_png(raw=b"\0" * 100)})),
            "bad filter": ("alice", FakeMojang({"alice": make_png(filters=(5,))})),
            "truncated": ("alice", FakeMojang({"alice": make_png()[:-20]})),
            "not a png": ("alice", FakeMojang({"alice": b"<html>" + b"x" * 100})),
            "trailing junk": ("alice", FakeMojang({"alice": make_png() + b"junk"})),
            "palette no PLTE": ("alice", FakeMojang({"alice": make_png(ctype=3)})),
            "palette index": ("alice", FakeMojang({"alice": make_png(ctype=3, plte=b"\1\2\3" * 4)})),
        }
        for label, (name, fetch) in cases.items():
            with self.subTest(label):
                skin._reset_state()
                result = self.call(name, fetch)
                self.assertMiss(result)
                self.assertEqual(repr(result), repr(MISS))
        self.assertLess(len(make_png(raw=b"\0" * 5_000_000)), skin.MAX_PNG_BYTES)  # bomb fits the cap

    def test_fetch_exception_is_a_miss(self):
        def boom(url, timeout, max_bytes):
            raise TimeoutError("slow")
        self.assertMiss(self.call("alice", boom))

    def test_default_skin_digest_is_a_miss(self):
        png = make_png()
        self.assertEqual(self.call("alice", FakeMojang({"alice": png}))[0], 200)
        skin._reset_state()
        skin._DEFAULT_SKIN_DIGESTS = frozenset({skin.pixel_digest(png)})
        self.assertMiss(self.call("alice", FakeMojang({"alice": png})))

    def test_digest_ignores_encoding_but_not_pixels(self):
        plain = make_png(filters=(0,))
        digest = skin.pixel_digest(plain)
        self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertEqual(digest, skin.pixel_digest(skin.sanitise_png(plain)))
        self.assertNotEqual(digest, skin.pixel_digest(make_png(height=32)))
        with self.assertRaises(ValueError):
            skin.pixel_digest(b"nope")

    def test_shipped_default_file_is_well_formed(self):
        digests = skin._load_default_digests()
        self.assertEqual(len(digests), 18)   # 9 built-in skins, wide and slim arms
        for d in digests:
            self.assertRegex(d, r"^[0-9a-f]{64}$")

    # --- hits -----------------------------------------------------------------

    def check_hit(self, png):
        fetch = FakeMojang({"alice": png})
        status, headers, body = self.call("alice", fetch)
        self.assertEqual(status, 200)
        self.assertEqual(headers, {
            "Content-Type": "image/png",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, max-age=86400",
            "Content-Disposition": 'inline; filename="skin.png"',
            "Cross-Origin-Resource-Policy": "same-origin",
            "Content-Length": str(len(body)),
        })
        self.assertNotEqual(body, png)  # re-emitted, never passed through
        self.assertNotIn(b"secret", body)
        self.assertEqual(skin.sanitise_png(body), body)  # output re-validates and is stable
        self.assertEqual(skin.pixel_digest(body), skin.pixel_digest(png))  # same pixels
        return body, fetch

    def test_rgba_64x64_strips_ancillary_chunks(self):
        junk = chunk(b"tEXt", b"Comment\0secret") + chunk(b"iTXt", b"k\0\0\0\0\0secret") + chunk(b"eXIf", b"secret")
        png = make_png(extra=junk, filters=(0, 1, 2, 3, 4))
        self.assertIn(b"tEXt", chunk_kinds(png))
        body, _ = self.check_hit(png)
        self.assertEqual(chunk_kinds(body), [b"IHDR", b"IDAT", b"IEND"])
        # Filtered input decodes to the same pixels as an unfiltered encoding would give.
        width, height = struct.unpack(">II", body[16:24])
        self.assertEqual((width, height), (64, 64))

    def test_unfilter_matches_reference_pixels(self):
        # Encode known pixels with each filter type by hand and check they round-trip.
        rows = [bytes((x * 31 + y * 17) % 256 for x in range(256)) for y in range(64)]
        raw, prev = b"", bytes(256)
        for y, row in enumerate(rows):
            ftype = y % 5
            line = bytearray()
            for x in range(256):
                a = row[x - 4] if x >= 4 else 0
                b = prev[x]
                c = prev[x - 4] if x >= 4 else 0
                p = a + b - c
                paeth = min((abs(p - a), 0, a), (abs(p - b), 1, b), (abs(p - c), 2, c))[2]
                pred = [0, a, b, (a + b) // 2, paeth][ftype]
                line.append((row[x] - pred) & 0xFF)
            raw += bytes([ftype]) + line
            prev = row
        _, _, _, pixels = skin._decode_png(make_png(raw=raw))
        self.assertEqual(pixels, b"".join(rows))

    def test_rgb_64x32(self):
        body, _ = self.check_hit(make_png(height=32, ctype=2, filters=(1, 4), trns=b"\0\1\0\2\0\3"))
        self.assertEqual(struct.unpack(">IIBB", body[16:26]), (64, 32, 8, 2))
        self.assertEqual(chunk_kinds(body), [b"IHDR", b"IDAT", b"IEND"])  # tRNS dropped for RGB

    def test_palette_keeps_plte_and_trns(self):
        plte = bytes(range(24))
        png = make_png(ctype=3, plte=plte, trns=b"\x00\x80", extra=chunk(b"tEXt", b"k\0secret"))
        body, _ = self.check_hit(png)
        self.assertEqual(chunk_kinds(body), [b"IHDR", b"PLTE", b"tRNS", b"IDAT", b"IEND"])
        self.assertIn(plte, body)

    def test_case_insensitive_allowlist(self):
        fetch = FakeMojang({"alice": make_png(), "bob_2": make_png()})
        self.assertEqual(self.call("ALICE", fetch, allow=["alice"])[0], 200)
        self.assertEqual(self.call("Bob_2", fetch, allow=iter(["BOB_2"]))[0], 200)
        self.assertMiss(self.call("alice", fetch, allow=[]))

    # --- host pinning -----------------------------------------------------------

    def test_http_texture_url_is_upgraded_and_hosts_are_pinned(self):
        _, fetch = self.check_hit(make_png())
        self.assertEqual(fetch.calls, [
            "https://api.mojang.com/users/profiles/minecraft/alice",
            f"https://sessionserver.mojang.com/session/minecraft/profile/{UUID}",
            f"https://textures.minecraft.net/texture/{TEX_HASH}",
        ])
        for url in fetch.calls:
            self.assertEqual(urlsplit(url).scheme, "https")
        self.assertEqual(urlsplit(fetch.calls[-1]).hostname, "textures.minecraft.net")

    def test_foreign_texture_urls_are_never_fetched(self):
        bad_urls = [
            f"http://textures.minecraft.net.evil.example/texture/{TEX_HASH}",
            f"http://evil.example/texture/{TEX_HASH}",
            f"http://textures.minecraft.net@evil.example/texture/{TEX_HASH}",
            f"http://user:pw@textures.minecraft.net/texture/{TEX_HASH}",
            f"http://textures.minecraft.net:8080/texture/{TEX_HASH}",
            f"http://TEXTURES.minecraft.net./texture/{TEX_HASH}",
            f"ftp://textures.minecraft.net/texture/{TEX_HASH}",
            f"//textures.minecraft.net/texture/{TEX_HASH}",
            f"http://textures.minecraft.net/texture/{TEX_HASH}/../../x",
            f"http://textures.minecraft.net/texture/{TEX_HASH}?next=http://evil.example",
            f"http://textures.minecraft.net/texture/{TEX_HASH}\n",
            "http://textures.minecraft.net/texture/ABCDEF0123456789",
            "http://textures.minecraft.net/other/" + TEX_HASH,
            f"http://[::1]/texture/{TEX_HASH}",
            "http://[bad/texture/x",
            "", None, 7,
        ]
        for url in bad_urls:
            with self.subTest(url=url):
                skin._reset_state()
                fetch = FakeMojang({"alice": {"png": make_png(), "url": url}})
                self.assertMiss(self.call("alice", fetch))
                self.assertEqual(len(fetch.calls), 2)
                self.assertEqual({urlsplit(u).netloc for u in fetch.calls},
                                 {"api.mojang.com", "sessionserver.mojang.com"})

    def test_get_refuses_unpinned_hosts(self):
        fetch = FakeMojang({})
        for url in ["http://api.mojang.com/x", "https://evil.example/x", "https://api.mojang.com:444/x",
                    "https://a@api.mojang.com/x"]:
            with self.assertRaises(skin._Upstream):
                skin._get(fetch, url, 10)
        self.assertEqual(fetch.calls, [])

    def test_redirect_is_a_miss(self):
        for entry in ({"session_status": 302}, {"texture_status": 301}):
            skin._reset_state()
            self.assertMiss(self.call("alice", FakeMojang({"alice": entry})))

    # --- rate limits, cache, timing ------------------------------------------------

    def test_per_ip_limit_applies_before_the_name_is_examined(self):
        clock = Clock(sleeping_advances=False)
        fetch = FakeMojang({"alice": make_png()})
        for _ in range(skin.IP_RATE_PER_MIN):
            self.assertMiss(self.call("!!", fetch, ip="1.2.3.4", clock=clock))
        results = [self.call(n, fetch, ip="1.2.3.4", clock=clock) for n in ("!!", "mallory", "alice")]
        for status, headers, _ in results:
            self.assertEqual(status, 429)
            self.assertGreaterEqual(int(headers["Retry-After"]), 1)
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[1], results[2])
        self.assertEqual(fetch.calls, [])
        self.assertEqual(self.call("alice", fetch, ip="5.6.7.8", clock=clock)[0], 200)  # other IPs unaffected
        clock.t += 5.1  # one token refills every 5 s
        self.assertEqual(self.call("alice", fetch, ip="1.2.3.4", clock=clock)[0], 200)
        self.assertEqual(self.call("alice", fetch, ip="1.2.3.4", clock=clock)[0], 429)

    def test_ip_table_is_bounded(self):
        clock = Clock(sleeping_advances=False)
        for i in range(skin.IP_TABLE_MAX + 50):
            self.call("!!", None, ip=f"ip{i}", clock=clock)
        self.assertEqual(len(skin._ip_buckets), skin.IP_TABLE_MAX)
        self.assertNotIn("ip0", skin._ip_buckets)

    def test_global_upstream_cap(self):
        clock = Clock(sleeping_advances=False)
        names = [f"player{i}" for i in range(skin.GLOBAL_LOOKUPS_PER_MIN + 1)]
        fetch = FakeMojang({n: make_png() for n in names})
        for n in names[:-1]:
            self.assertEqual(self.call(n, fetch, allow=names, clock=clock)[0], 200)
        seen = len(fetch.calls)
        self.assertMiss(self.call(names[-1], fetch, allow=names, clock=clock))  # generic miss, not 429
        self.assertEqual(len(fetch.calls), seen)
        self.assertEqual(self.call(names[0], fetch, allow=names, clock=clock)[0], 200)  # cached still served
        clock.t += 60
        self.assertEqual(self.call(names[-1], fetch, allow=names, clock=clock)[0], 200)  # cap miss not cached

    def test_cache_hit_avoids_second_upstream_call(self):
        fetch = FakeMojang({"alice": make_png()})
        first = self.call("alice", fetch)
        self.assertEqual(self.call("Alice", fetch), first)
        self.assertEqual(len(fetch.calls), 3)
        self.clock.t += skin.TTL_HIT_S + 1
        self.call("alice", fetch)
        self.assertEqual(len(fetch.calls), 6)

    def test_negative_results_are_cached_with_shorter_ttls(self):
        fetch = FakeMojang({})
        self.assertMiss(self.call("alice", fetch))
        self.assertMiss(self.call("alice", fetch))
        self.assertEqual(len(fetch.calls), 1)
        self.clock.t += skin.TTL_NO_SKIN_S + 1
        self.call("alice", fetch)
        self.assertEqual(len(fetch.calls), 2)

        skin._reset_state()
        fetch = FakeMojang({"alice": {"session_status": 503}})
        self.call("alice", fetch)
        self.clock.t += skin.TTL_ERROR_S - 5
        self.call("alice", fetch)
        self.assertEqual(len(fetch.calls), 2)
        self.clock.t += 10
        self.call("alice", fetch)
        self.assertEqual(len(fetch.calls), 4)

    def test_cache_is_bounded(self):
        clock = Clock(sleeping_advances=False)
        names = [f"p{i:03d}" for i in range(skin.CACHE_MAX + 20)]
        for n in names:
            clock.t += 10  # keep the global cap out of the way
            self.call(n, FakeMojang({}), allow=names, clock=clock)
        self.assertEqual(len(skin._cache), skin.CACHE_MAX)

    def test_miss_timing_floor(self):
        def slow_fetch(url, timeout, max_bytes):
            self.clock.t += 0.1
            return 404, b""
        for name, fetch in [("!!", None), ("mallory", None), ("alice", slow_fetch), ("alice", slow_fetch)]:
            start = self.clock.t
            self.clock.slept.clear()
            self.assertMiss(self.call(name, fetch))
            elapsed = self.clock.t - start
            self.assertGreaterEqual(elapsed, skin.MISS_FLOOR_S - 1e-9)
            self.assertLessEqual(elapsed, skin.MISS_FLOOR_S + skin.MISS_JITTER_S + 1e-9)
            self.assertEqual(len(self.clock.slept), 1)

    def test_miss_slower_than_floor_does_not_sleep(self):
        def very_slow(url, timeout, max_bytes):
            self.clock.t += 2
            return 500, b""
        self.assertMiss(self.call("alice", very_slow))
        self.assertEqual(self.clock.slept, [])

    def test_hits_wait_out_the_same_floor_as_misses(self):
        fetch = FakeMojang({"alice": make_png()})
        t0 = self.clock.t
        self.assertEqual(self.call("alice", fetch)[0], 200)  # a new lookup
        first = self.clock.t - t0
        t0 = self.clock.t
        self.assertEqual(self.call("alice", fetch)[0], 200)  # already in memory
        again = self.clock.t - t0
        for took in (first, again):  # neither is quicker than the floor, so "already looked up" does not show
            self.assertGreaterEqual(took, skin.MISS_FLOOR_S)
            self.assertLessEqual(took, skin.MISS_FLOOR_S + skin.MISS_JITTER_S + 1e-9)

    def test_one_address_cannot_use_up_the_global_lookup_cap(self):
        clock = Clock(sleeping_advances=False)
        names = [f"player{i}" for i in range(skin.IP_LOOKUPS_PER_MIN + 2)]
        fetch = FakeMojang({n: make_png() for n in names})
        for n in names[:skin.IP_LOOKUPS_PER_MIN]:
            self.assertEqual(self.call(n, fetch, allow=names, ip="10.9.9.9", clock=clock)[0], 200)
        seen = len(fetch.calls)
        self.assertMiss(self.call(names[-2], fetch, allow=names, ip="10.9.9.9", clock=clock))  # its share is spent
        self.assertEqual(len(fetch.calls), seen)
        self.assertEqual(self.call(names[0], fetch, allow=names, ip="10.9.9.9", clock=clock)[0], 200)  # known names still served
        self.assertEqual(self.call(names[-1], fetch, allow=names, ip="10.9.9.8", clock=clock)[0], 200)  # others unaffected

    def test_too_many_at_once_get_an_immediate_429(self):
        inside = []

        def slow_fetch(url, timeout, max_bytes):  # while one request is inside, others arrive
            if not inside:
                inside.append(1)
                for i in range(skin.MAX_IN_FLIGHT - 1):
                    self.assertMiss(self.call("x", slow_fetch, allow=()))  # still room
                slept = len(self.clock.slept)
                status, headers, _ = self.call("alice", slow_fetch)
                self.assertEqual((status, headers["Retry-After"]), (429, "1"))
                self.assertEqual(len(self.clock.slept), slept)  # refused at once, not held back
            return 404, b""
        self.assertMiss(self.call("alice", slow_fetch))
        self.assertEqual(skin._in_flight[0], 0)
        self.assertMiss(self.call("bob_2", slow_fetch))  # and it recovers


# The three upstream answers in the exact format Mojang sends them (layout, key names and key order
# as observed from the live services in December 2026). All values are made up.
REC_UUID = "0a1b2c3d4e5f40718293a4b5c6d7e8f9"
REC_TEX = "5d" * 32
REC_PROFILE = ('{\n  "id" : "%s",\n  "name" : "Made_Up_Name"\n}' % REC_UUID).encode()
REC_TEXTURES = ('{\n  "timestamp" : 1798089367286,\n  "profileId" : "%s",\n  "profileName" : "Made_Up_Name",\n'
                '  "textures" : {\n    "SKIN" : {\n      "url" : "http://textures.minecraft.net/texture/%s",\n'
                '      "metadata" : {\n        "model" : "slim"\n      }\n    },\n'
                '    "CAPE" : {\n      "url" : "http://textures.minecraft.net/texture/%s"\n    }\n  }\n}'
                % (REC_UUID, REC_TEX, "ee" * 32)).encode()
REC_SESSION = ('{\n  "id" : "%s",\n  "name" : "Made_Up_Name",\n  "properties" : [ {\n    "name" : "textures",\n'
               '    "value" : "%s"\n  } ],\n  "profileActions" : [ ]\n}'
               % (REC_UUID, base64.b64encode(REC_TEXTURES).decode())).encode()
REC_NOT_FOUND = (b'{\n  "path" : "/users/profiles/minecraft/nobody_here",\n'
                 b'  "errorMessage" : "Couldn\'t find any profile with name nobody_here"\n}')


class RecordedFormatTest(unittest.TestCase):
    """handle_skin against upstream answers shaped exactly like the real ones."""

    def setUp(self):
        skin._reset_state()
        self.clock, self.calls, self.png = Clock(), [], make_png()

    def fetch(self, url, timeout, max_bytes):
        self.calls.append(url)
        return {
            skin.PROFILE_URL + "made_up_name": (200, REC_PROFILE),
            skin.PROFILE_URL + "Made_Up_Name": (200, REC_PROFILE),
            skin.SESSION_URL + REC_UUID: (200, REC_SESSION),
            "https://textures.minecraft.net/texture/" + REC_TEX: (200, self.png),
        }.get(url, (404, REC_NOT_FOUND))

    def ask(self, name, allow=("Made_Up_Name", "nobody_here")):
        return skin.handle_skin(name, "198.51.100.7", list(allow), fetch=self.fetch, now=self.clock.now, sleep=self.clock.sleep)

    def test_allowlisted_name_gets_their_skin(self):
        status, headers, body = self.ask("Made_Up_Name")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/png")
        self.assertEqual(skin.pixel_digest(body), skin.pixel_digest(self.png))
        self.assertEqual(len(self.calls), 3)
        self.assertTrue(all(u.startswith("https://") for u in self.calls))  # the http texture URL is upgraded
        self.assertEqual(self.calls[2], "https://textures.minecraft.net/texture/" + REC_TEX)  # the skin, never the cape

    def test_second_ask_is_served_from_memory(self):
        self.ask("Made_Up_Name")
        status, _, _ = self.ask("made_up_name")
        self.assertEqual((status, len(self.calls)), (200, 3))

    def test_unknown_and_not_allowed_names_look_the_same(self):
        unknown = self.ask("nobody_here")  # allowed, but Mojang has no such player
        calls = len(self.calls)
        stranger = self.ask("Stranger_99")  # a real-looking name that is not on the list
        self.assertEqual(unknown, MISS)
        self.assertEqual(stranger, MISS)
        self.assertEqual(len(self.calls), calls)  # nothing is fetched for a name that is not allowed

    def test_without_a_list_any_real_name_is_answered(self):
        status, _, _ = skin.handle_skin("Made_Up_Name", "198.51.100.8", None, fetch=self.fetch, now=self.clock.now, sleep=self.clock.sleep)
        self.assertEqual(status, 200)
        self.assertEqual(skin.handle_skin("nobody_here", "198.51.100.8", None, fetch=self.fetch, now=self.clock.now, sleep=self.clock.sleep), MISS)


if __name__ == "__main__":
    unittest.main()
