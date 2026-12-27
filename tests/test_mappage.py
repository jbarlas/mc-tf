"""The world map on the page: the rules in functions/maps.py, the two routes (GET /api/map and
GET /api/map/tile), what the status says about the map and where players are, and what Start
does for it (the upload policy, waking a server that has stopped by itself).

The bucket is a dict here and signing is a stub: nothing touches the network."""

import base64
import json
import os
import re
import struct
import sys
import time
import unittest
import zlib
from datetime import datetime, timezone

from helpers import FUNCTIONS, MOD_EMAIL, OWNER_EMAIL, ROOT, FakeCompute, FakeRequest, id_token, load_agent, load_main

if FUNCTIONS not in sys.path:
    sys.path.insert(0, FUNCTIONS)
import maps  # noqa: E402 - pure logic, no Google modules

KEY = "friend-token"
SA = "page@test-project.iam.gserviceaccount.com"
BUCKET = "exports-bkt"
ROLES = ("friend", "moderator", "owner")
NOT_FOUND = {"error": "Not found."}
KINDS = {"png": "image/png", "json": "application/json"}
POLICY_FIELDS = {"policy", "x-goog-algorithm", "x-goog-credential", "x-goog-date", "x-goog-signature"}


def conditions(doc, kind):
    """The conditions of one of the two signed policies in an upload policy document."""
    policy = json.loads(base64.b64decode(doc[kind]["fields"]["policy"], validate=True))
    assert set(policy) == {"expiration", "conditions"}, policy
    return policy["conditions"]


def key_rule(cond):
    """The one rule about the object's name, or a failure if there isn't exactly one."""
    rules = [c for c in cond if (isinstance(c, list) and "$key" in c) or (isinstance(c, dict) and "key" in c)]
    assert len(rules) == 1 and rules[0][:2] == ["starts-with", "$key"] and len(rules[0]) == 3, rules
    return rules[0][2]


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def png(width=512, height=512, depth=8, colour=6, interlace=0, extra=b"", fill=0):
    """A real PNG (correct chunks and checksums); the defaults are what the renderer writes."""
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[colour]
    rows = (b"\0" + bytes([fill]) * (width * channels * depth // 8)) * height
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, depth, colour, 0, 0, interlace))
            + extra + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


TILE = png()
TILE_2 = png(fill=200)


def heights_png(at=None, first=0, rest=2, extra=b"", parts=1, pad=b"", rows=512):
    """A heights tile as the renderer writes one (scripts/mc-map/mc-map.py: png_bytes of
    height_image; tests/test_map.py checks the real thing against maps.height_at): red and green
    hold y + 2048, alpha 255 where there is a block, filter 0 on the first row and 2 ("up") on the
    rest. at: {(x, z): y, or (red, green, blue, alpha) to write a pixel as it is}.
    The other arguments damage it: other filter bytes, a chunk before the pixel data, the pixel
    data in several IDAT chunks, bytes after the last row, fewer rows."""
    width = 512 * 4
    lines = {}
    for (x, z), y in (at or {}).items():
        px = y if isinstance(y, tuple) else ((y + 2048) >> 8, (y + 2048) & 255, 0, 255)
        lines.setdefault(z, bytearray(width))[x * 4:x * 4 + 4] = bytes(px)
    blank, raw = bytes(width), bytearray()
    for z in range(rows):
        here, above = lines.get(z, blank), lines.get(z - 1, blank)
        if z == 0 or (here is blank and above is blank):
            raw += bytes([first if z == 0 else rest]) + here
        else:
            raw += bytes([rest]) + bytes((a - b) & 255 for a, b in zip(here, above))
    packed = zlib.compress(bytes(raw) + pad, 6)
    step = -(-len(packed) // parts)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 512, 512, 8, 6, 0, 0, 0)) + extra
            + b"".join(chunk(b"IDAT", packed[i:i + step]) for i in range(0, len(packed), step)) + chunk(b"IEND", b""))


HEIGHTS = heights_png({(10, 20): 74, (10, 21): 75, (10, 22): 75, (11, 20): -3, (0, 0): -64, (511, 511): 319, (300, 7): 0})
HEIGHTS_2 = heights_png({(511, 5): 201})


def index(dims=None, **over):
    doc = {"v": 1, "at": 1700000000, "left": 3,
           "dims": dims if dims is not None else {
               "over": {"at": 1700000000, "tiles": {"0": {"0_0": 7, "-1_2": 9, "5_5": 1}, "1": {"0_0": 8}}},
               "nether": {"at": 1699999999, "tiles": {"0": {"0_0": 4}}}}}
    doc.update(over)
    return doc


MARKERS = {"v": 1, "at": 1700000001, "spawn": {"x": 8, "y": 64, "z": -24},
           "over": {"portals": [[100, 70, -200]], "beds": [[12, 65, 40, "Alex"], [13, 65, 40, None]],
                    "allbeds": [[30, 64, 50], [31, 64, 50]]},
           "nether": {"portals": [[12, 80, -25]], "beds": [[1, 2, 3, "Sam"]], "allbeds": [[1, 2, 3]]},
           "end": {"portals": [[0, 60, 0]], "beds": [[4, 5, 6, "Sam"]], "allbeds": [[4, 5, 6]]}}
OVER_STAFF = {"portals": [[100, 70, -200]], "beds": [[12, 65, 40, "Alex"], [13, 65, 40, None]],
              "allbeds": [[30, 64, 50], [31, 64, 50]]}
NETHER_STAFF = {"portals": [[12, 80, -25]], "beds": [], "allbeds": []}


def keys_of(v):
    """Every key anywhere in a JSON value."""
    if isinstance(v, dict):
        for k, x in v.items():
            yield k
            yield from keys_of(x)
    elif isinstance(v, list):
        for x in v:
            yield from keys_of(x)


# --------------------------------------------------------------------------
# maps.py
# --------------------------------------------------------------------------

class UploadPolicy(unittest.TestCase):
    NOW = 1766577600   # 2025-12-24T12:00:00Z
    SIG = b"\x00\x01\xfe\xff" + bytes(range(16))

    def make(self, world="world", **kw):
        self.signed = []

        def sign(data):
            self.signed.append(data)
            return self.SIG + bytes([len(self.signed)])              # a different signature for each thing signed
        return maps.upload_policy(sign, SA, BUCKET, world, self.NOW, **kw)

    def test_the_document(self):
        doc = self.make()
        self.assertEqual(set(doc), {"v", "bucket", "world", "prefix", "exp", "png", "json"})
        self.assertEqual({k: doc[k] for k in ("v", "bucket", "world", "prefix")},
                         {"v": 2, "bucket": BUCKET, "world": "world", "prefix": "maptiles/world/"})
        for kind, ctype in KINDS.items():
            self.assertEqual(set(doc[kind]), {"type", "max_bytes", "fields"}, kind)
            self.assertEqual((doc[kind]["type"], doc[kind]["max_bytes"]), (ctype, 1_000_000), kind)
            self.assertEqual(set(doc[kind]["fields"]), POLICY_FIELDS, kind)
        self.assertEqual((maps.MAX_TILE_BYTES, maps.MAX_JSON_BYTES), (1_000_000, 1_000_000))
        self.assertEqual(maps.UPLOAD_KINDS, {"png": ("image/png", 1_000_000), "json": ("application/json", 1_000_000)})
        self.assertNotIn("fields", doc)                              # no policy for "anything": only the two kinds
        self.assertNotIn("max_bytes", doc)
        self.assertLess(len(json.dumps(doc, separators=(",", ":"), sort_keys=True)), 8000)   # it goes into metadata as JSON

    def test_each_policy_allows_one_type_in_the_worlds_folder_and_nothing_else(self):
        doc = self.make()
        for kind, ctype in KINDS.items():
            cond = conditions(doc, kind)
            self.assertEqual(cond, [
                {"bucket": BUCKET},
                ["starts-with", "$key", "maptiles/world/"],
                {"Content-Type": ctype},
                ["content-length-range", 1, 1_000_000],
                {"x-goog-algorithm": "GOOG4-RSA-SHA256"},
                {"x-goog-credential": f"{SA}/20251224/auto/storage/goog4_request"},
                {"x-goog-date": "20251224T120000Z"},
            ], kind)                                                  # those and no more
            # The type is an exact match (an object, not a starts-with), and there is one of it.
            types = [c for c in cond if "Content-Type" in c or "$Content-Type" in c or "content-type" in json.dumps(c).lower()]
            self.assertEqual(types, [{"Content-Type": ctype}], kind)
            self.assertEqual([c for c in cond if isinstance(c, list) and c[0] == "starts-with"],
                             [["starts-with", "$key", "maptiles/world/"]], kind)   # the only prefix rule is the key's
            self.assertEqual([c for c in cond if isinstance(c, dict) and "bucket" in c], [{"bucket": BUCKET}], kind)
            # A POST policy can only create objects. Nothing in it names another verb, an ACL,
            # a redirect or another folder of the bucket.
            text = json.dumps(cond).lower()
            for word in ("get", "read", "list", "delete", "acl", "exports/", "logs/", "redirect", "public", "$bucket"):
                self.assertNotIn(word, text, (kind, word))
        self.assertNotIn("image/png", json.dumps(conditions(doc, "json")))
        self.assertNotIn("application/json", json.dumps(conditions(doc, "png")))

    def test_the_key_prefix_is_that_worlds_own_folder(self):
        for world in ("world", "second", "a1", "my-world-2", "x" * 32):
            doc = self.make(world)
            self.assertEqual((doc["world"], doc["prefix"]), (world, f"maptiles/{world}/"))
            for kind in KINDS:
                prefix = key_rule(conditions(doc, kind))
                self.assertEqual(prefix, f"maptiles/{world}/", (world, kind))
                self.assertEqual(prefix, maps.PREFIX + world + "/")
                self.assertNotEqual(prefix, "maptiles/")             # not the folder of every world
                # Its own objects are inside; another world's, and the rest of the bucket, are not.
                self.assertTrue(maps.object_name(world, "map.json").startswith(prefix))
                self.assertTrue(maps.object_name(world, "markers.json").startswith(prefix))
                self.assertTrue(f"maptiles/{world}/over/0/0_0.png".startswith(prefix))
                for other in ("other", world + "2", world + "-b", world[:-1], "world-two"):
                    if other != world:
                        self.assertFalse(f"maptiles/{other}/map.json".startswith(prefix), (world, other))
                        self.assertFalse(f"maptiles/{other}/over/0/0_0.png".startswith(prefix), (world, other))
                for key in ("maptiles/map.json", "maptiles/", f"maptiles/{world}", f"exports/{world}/x.png",
                            f"logs/{world}/map.json", f"{world}/map.json", f"/maptiles/{world}/map.json"):
                    self.assertFalse(key.startswith(prefix), (world, key))
        self.assertEqual(self.make("second")["png"]["fields"]["policy"] == self.make("world")["png"]["fields"]["policy"], False)

    def test_a_world_whose_name_begins_with_anothers_is_still_outside(self):
        # The folder's closing slash is in the prefix: "world" does not open "world2/" or "world-nether/".
        prefix = key_rule(conditions(self.make("world"), "png"))
        self.assertTrue(prefix.endswith("/"))
        for key in ("maptiles/world2/map.json", "maptiles/world-nether/over/0/0_0.png", "maptiles/worldmap.json"):
            self.assertFalse(key.startswith(prefix), key)

    def test_a_bad_world_name_is_refused(self):
        for world in ("", "a", "World", "-world", "wor ld", "world/", "a/b", "..", "../exports", "world\n", "x" * 33,
                      "w\u00f6rld", "*", "world/../other"):
            with self.assertRaises(AssertionError, msg=world):
                self.make(world)
            self.assertEqual(self.signed, [], world)                  # and nothing was signed for it
        for world in (None, 5, ["world"], b"world"):
            with self.assertRaises((AssertionError, TypeError), msg=world):
                self.make(world)
            self.assertEqual(self.signed, [], world)

    def test_expiry(self):
        doc = self.make()
        want = self.NOW + maps.POLICY_SECONDS
        self.assertEqual(maps.POLICY_SECONDS, 2 * 86400)
        self.assertEqual(doc["exp"], want)
        text = datetime.fromtimestamp(want, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.assertEqual(text, "2025-12-26T12:00:00Z")
        for kind in KINDS:                                            # both end together, at what the document says
            self.assertEqual(json.loads(base64.b64decode(doc[kind]["fields"]["policy"]))["expiration"], text, kind)
        self.assertLessEqual(maps.POLICY_SECONDS, 7 * 86400)   # Cloud Storage refuses a longer V4 policy
        short = self.make(seconds=60)
        self.assertEqual(short["exp"], self.NOW + 60)
        for kind in KINDS:
            self.assertEqual(json.loads(base64.b64decode(short[kind]["fields"]["policy"]))["expiration"], "2025-12-24T12:01:00Z")
        self.assertEqual(self.make(seconds=7 * 86400)["exp"], self.NOW + 7 * 86400)
        for seconds in (7 * 86400 + 1, 30 * 86400, 0, -5):
            with self.assertRaises(AssertionError):
                self.make(seconds=seconds)
        # A clock with fractions gives the same whole-second answer.
        self.assertEqual(maps.upload_policy(lambda b: b"", SA, BUCKET, "world", self.NOW + 0.9)["exp"], want)

    def test_size_limits(self):
        doc = self.make()
        for kind, limit in (("png", maps.MAX_TILE_BYTES), ("json", maps.MAX_JSON_BYTES)):
            self.assertEqual(doc[kind]["max_bytes"], limit)
            ranges = [c for c in conditions(doc, kind) if isinstance(c, list) and c[0] == "content-length-range"]
            self.assertEqual(ranges, [["content-length-range", 1, limit]], kind)   # one range, from one byte up
            self.assertLessEqual(limit, 1_000_000)
        with self.assertRaises(TypeError):                           # the caller can no longer ask for more
            self.make(max_bytes=10**8)

    def test_each_signature_is_over_its_own_policy_bytes(self):
        doc = self.make()
        png, js = doc["png"]["fields"], doc["json"]["fields"]
        self.assertNotEqual(png["policy"], js["policy"])
        self.assertEqual(sorted(self.signed), sorted([png["policy"].encode(), js["policy"].encode()]))   # twice, exactly what is sent
        for f in (png, js):
            n = self.signed.index(f["policy"].encode()) + 1
            self.assertEqual(f["x-goog-signature"], (self.SIG + bytes([n])).hex())
            self.assertRegex(f["x-goog-signature"], r"^[0-9a-f]+\Z")
            self.assertEqual(set(f), POLICY_FIELDS)
            self.assertEqual((f["x-goog-algorithm"], f["x-goog-credential"], f["x-goog-date"]),
                             ("GOOG4-RSA-SHA256", f"{SA}/20251224/auto/storage/goog4_request", "20251224T120000Z"))
        self.assertNotEqual(png["x-goog-signature"], js["x-goog-signature"])
        json.dumps(doc)   # goes into metadata as JSON

    def test_the_vm_accepts_what_the_page_writes(self):
        """mc-agent checks the document again by its own rules: the two sides must agree."""
        agent = load_agent()
        doc = maps.upload_policy(lambda data: bytes(range(256)), SA, "test-project-mc-maps", "second", self.NOW)
        got = agent.parse_map_policy(json.dumps(doc, separators=(",", ":"), sort_keys=True), self.NOW)
        self.assertEqual(got, {"bucket": "test-project-mc-maps", "world": "second",
                               "png": {"type": "image/png", "max_bytes": 1_000_000, "fields": doc["png"]["fields"]},
                               "json": {"type": "application/json", "max_bytes": 1_000_000, "fields": doc["json"]["fields"]}})
        self.assertEqual(agent.MAP_TYPES, {k: v[0] for k, v in maps.UPLOAD_KINDS.items()})
        self.assertEqual(agent.MAP_FILE_MAX, max(v[1] for v in maps.UPLOAD_KINDS.values()))
        self.assertIsNotNone(agent.parse_map_policy(json.dumps(doc), self.NOW + maps.POLICY_SECONDS - 61))
        self.assertIsNone(agent.parse_map_policy(json.dumps(doc), self.NOW + maps.POLICY_SECONDS))
        # And what the VM sends is what the policy asks for: the key in the folder, the exact type.
        body = agent.post_body(got["png"]["fields"], "maptiles/second/over/0/0_0.png", got["png"]["type"], b"x", "mcmapB")
        self.assertIn(b'name="Content-Type"\r\n\r\nimage/png\r\n', body)
        self.assertIn(b'name="key"\r\n\r\n' + key_rule(conditions(doc, "png")).encode(), body)


class ObjectNames(unittest.TestCase):
    def test_names(self):
        self.assertEqual(maps.object_name("world", "map.json"), "maptiles/world/map.json")
        self.assertEqual(maps.object_name("my-world-2", "markers.json"), "maptiles/my-world-2/markers.json")
        self.assertEqual(maps.tile_object("world", "nether", 3, -12, 7), "maptiles/world/nether/3/-12_7.png")

    def test_nothing_else_can_be_named(self):
        for world, name in (("world", "other.json"), ("world", "../map.json"), ("../exports", "map.json"),
                            ("", "map.json"), ("World", "map.json"), ("a/b", "map.json"), ("world\n", "map.json")):
            with self.assertRaises(AssertionError):
                maps.object_name(world, name)
        for args in (("../x", "over", 0, 0, 0), ("world", "sky", 0, 0, 0), ("world", "over", 4, 0, 0),
                     ("world", "over", -1, 0, 0), ("world", "over", 0, 10**6, 0), ("world", "over", 0, 0, -10**6),
                     ("world", "over", 0, "1", 0), ("world", "over", 0, 1.5, 0), ("world", "over/..", 0, 0, 0)):
            with self.assertRaises(AssertionError):
                maps.tile_object(*args)


class CleanIndex(unittest.TestCase):
    def test_a_good_index_passes(self):
        got = maps.clean_index(index())
        self.assertEqual(got, {"at": 1700000000, "left": 3, "dims": {
            "over": {"at": 1700000000, "tiles": {"0": {"0_0": 7, "-1_2": 9, "5_5": 1}, "1": {"0_0": 8}, "2": {}, "3": {}}},
            "nether": {"at": 1699999999, "tiles": {"0": {"0_0": 4}, "1": {}, "2": {}, "3": {}}}}})

    def test_nothing_is_none(self):
        for bad in (None, "", "x", 5, [], [index()], {}, {"v": 1}, {"v": 2, "dims": index()["dims"]},
                    {"v": "1", "dims": index()["dims"]}, {"v": 1, "dims": []}, {"v": 1, "dims": "over"},
                    {"v": 1, "dims": {}}, {"v": 1, "dims": {"over": None}}, {"v": 1, "dims": {"over": {"tiles": []}}},
                    {"v": 1, "dims": {"over": {"tiles": {"0": {}}}}}, {"v": 1, "dims": {"sky": {"tiles": {"0": {"0_0": 1}}}}}):
            self.assertIsNone(maps.clean_index(bad), bad)

    def test_wrong_types_are_dropped(self):
        got = maps.clean_index({"v": 1, "at": "now", "left": -4, "seed": "12345", "name": "<b>", "dims": {
            "over": {"at": [1], "seed": 99, "tiles": {
                "0": {"0_0": 1, "1_1": True, "2_2": False, "3_3": "4", "4_4": 1.5, "5_5": None, "6_6": [1], "7_7": -1,
                      "8_8": 2**32 + 1, "9_9": 2**32},
                "1": ["0_0"], "2": "x", "3": {"1_1": 2}, "4": {"0_0": 1}, "-1": {"0_0": 1}, "y64": {"0_0": 1}}},
            "nether": "x", "end": {"tiles": {"0": "nope", "1": {"0_0": 1}}},   # no level 0: no map of it
            "sky": {"tiles": {"0": {"0_0": 1}}}}})
        self.assertEqual(got, {"at": 0, "left": 0, "dims": {"over": {"at": 0, "tiles": {
            "0": {"0_0": 1, "9_9": 2**32}, "1": {}, "2": {}, "3": {"1_1": 2}}}}})
        self.assertNotIn("seed", set(keys_of(got)))

    def test_odd_tile_keys_are_dropped(self):
        odd = ["../x", "..", "0_0.png", "0_0/../../exports/a", "0", "_", "0_", "_0", "0__0", " 0_0", "0_0 ", "0_0\n",
               "+1_1", "1.0_2", "1e3_1", "0x1_1", "1234567_0", "0_-1234567", "--1_0", "١_١", "a_b", "0_0_0", "", "over/0/0_0",
               "%2e%2e_0", "0_0\x00"]
        doc = index({"over": {"tiles": {"0": {**{k: 1 for k in odd}, "0_0": 1, "-999999_999999": 2}}}})
        self.assertEqual(maps.clean_index(doc)["dims"]["over"]["tiles"]["0"], {"0_0": 1, "-999999_999999": 2})
        # Every key that passes makes an object name inside maptiles/<world>/<dim>/<level>/ and nowhere else.
        for key in maps.clean_index(doc)["dims"]["over"]["tiles"]["0"]:
            x, z = (int(n) for n in key.split("_"))
            self.assertEqual(maps.tile_object("world", "over", 0, x, z), f"maptiles/world/over/0/{key}.png")

    def test_a_missing_level_0_drops_the_dimension(self):
        got = maps.clean_index(index({"over": {"tiles": {"0": {"0_0": 1}}},
                                      "nether": {"tiles": {"1": {"0_0": 1}, "2": {"0_0": 1}}},
                                      "end": {"tiles": {"0": {"bad": 1}, "1": {"0_0": 1}}}}))
        self.assertEqual(list(got["dims"]), ["over"])
        self.assertIsNone(maps.clean_index(index({"nether": {"tiles": {"1": {"0_0": 1}}}})))

    def test_a_huge_index_is_capped(self):
        many = {f"{i}_{i}": i for i in range(maps.MAX_TILES + 500)}
        got = maps.clean_index(index({"over": {"tiles": {"0": dict(many), "1": dict(many)}}}))
        for level in ("0", "1"):
            self.assertEqual(len(got["dims"]["over"]["tiles"][level]), maps.MAX_TILES)
        # The cap is on what is read, so junk can't be used to make it look further either.
        junk = {**{f"junk{i}": 1 for i in range(maps.MAX_TILES)}, "0_0": 1}
        self.assertIsNone(maps.clean_index(index({"over": {"tiles": {"0": junk}}})))

    def test_only_known_keys_come_out(self):
        got = maps.clean_index(index(extra={"a": 1}, html="<img src=x onerror=alert(1)>"))
        self.assertEqual(set(got), {"at", "left", "dims"})
        for d in got["dims"].values():
            self.assertEqual(set(d), {"at", "tiles"})
            self.assertEqual(set(d["tiles"]), {"0", "1", "2", "3"})
        self.assertNotIn("<", json.dumps(got))


class CleanMarkers(unittest.TestCase):
    def test_good_markers_pass(self):
        self.assertEqual(maps.clean_markers(MARKERS), {
            "at": 1700000001, "spawn": {"x": 8, "y": 64, "z": -24},
            "over": OVER_STAFF,
            "nether": NETHER_STAFF,                                  # beds only in the overworld
            "end": {"portals": [], "beds": [], "allbeds": []}})      # and no portals in the end

    def test_nothing_is_none(self):
        for bad in (None, "", 3, [], [MARKERS], {}, {"v": 2}, {"v": "1"}, dict(MARKERS, v=0)):
            self.assertIsNone(maps.clean_markers(bad), bad)

    def test_an_empty_document_has_the_fixed_shape(self):
        empty = {"at": 0, "spawn": None, **{d: {"portals": [], "beds": [], "allbeds": []} for d in maps.DIMS}}
        self.assertEqual(maps.clean_markers({"v": 1}), empty)
        self.assertEqual(maps.clean_markers({"v": 1, "at": "x", "spawn": "here", "over": [], "nether": 5, "end": None}), empty)
        self.assertEqual(maps.clean_markers({"v": 1, "over": {"portals": "x", "beds": {"0": [1, 2, 3]}}}), empty)

    def test_hostile_points_are_dropped(self):
        lim = maps.WORLD_LIMIT
        bad = [[lim + 1, 64, 0], [0, 64, -lim - 1], [0, 4097, 0], [0, -4097, 0], ["1", 64, 1], [1, "64", 1], [1.5, 64, 1],
               [1, 64, 2.0], [True, 64, 1], [1, False, 1], [None, 64, 1], [1, 64], [1, 64, 1, 1], [], "1,64,1", 7, None,
               {"x": 1, "y": 64, "z": 1}, {"x": 1, "y": 64, "z": 1, "name": "Alex"}, [[1, 64, 1]], [1, 64, [1]],
               [10**30, 64, 1], [float("inf"), 64, 1], [float("nan"), 64, 1]]
        good = [[lim, 4096, -lim], [-lim, -4096, lim], [0, 0, 0]]
        got = maps.clean_markers({"v": 1, "over": {"portals": bad + good, "allbeds": good + bad}})
        self.assertEqual(got["over"], {"portals": good, "beds": [], "allbeds": good})
        named = [p + ["Alex"] for p in bad if isinstance(p, list)] + [[1, 64], [1, 64, 1, "Alex", 2], ["Alex"]]
        got = maps.clean_markers({"v": 1, "over": {"beds": named + [[0, 0, 0, "Alex"]]}})
        self.assertEqual(got["over"]["beds"], [[0, 0, 0, "Alex"]])

    def test_a_bed_name_is_a_minecraft_name_or_none(self):
        cases = [("Alex", "Alex"), ("a_b_9", "a_b_9"), ("x" * 16, "x" * 16), ("x" * 17, None), ("", None), ("<b>", None),
                 ("Al ex", None), ("Alex's", None), ("\u00c4lex", None), ("Alex\n", None), (7, None), (None, None),
                 (["Alex"], None), ({"n": 1}, None), (True, None)]
        for i, (name, want) in enumerate(cases):
            got = maps.clean_markers({"v": 1, "over": {"beds": [[i, 64, 0, name]]}})
            self.assertEqual(got["over"]["beds"], [[i, 64, 0, want]], name)

    def test_beds_from_before_names_are_all_beds(self):
        # A markers.json the VM wrote before beds had names: every bed, unnamed, in "beds".
        got = maps.clean_markers({"v": 1, "over": {"portals": [], "beds": [[1, 64, 1], [2, 64, 2]]}})
        self.assertEqual(got["over"], {"portals": [], "beds": [], "allbeds": [[1, 64, 1], [2, 64, 2]]})
        # A player's bed is never listed twice.
        got = maps.clean_markers({"v": 1, "over": {"beds": [[1, 64, 1, "Alex"]], "allbeds": [[1, 64, 1], [3, 64, 3]]}})
        self.assertEqual(got["over"], {"portals": [], "beds": [[1, 64, 1, "Alex"]], "allbeds": [[3, 64, 3]]})

    def test_spawn_is_three_whole_numbers_or_nothing(self):
        lim = maps.WORLD_LIMIT
        for spawn in ({"x": 1, "y": 64}, {"x": "1", "y": 64, "z": 1}, {"x": 1.0, "y": 64, "z": 1}, {"x": True, "y": 64, "z": 1},
                      {"x": lim + 1, "y": 64, "z": 1}, {"x": 1, "y": 5000, "z": 1}, [1, 64, 1], "1,64,1", None, 5):
            self.assertIsNone(maps.clean_markers({"v": 1, "spawn": spawn})["spawn"], spawn)
        got = maps.clean_markers({"v": 1, "spawn": {"x": -lim, "y": -64, "z": lim, "seed": 1, "name": "<b>", "yaw": 3}})
        self.assertEqual(got["spawn"], {"x": -lim, "y": -64, "z": lim})

    def test_extra_keys_are_dropped(self):
        got = maps.clean_markers(dict(MARKERS, seed="-4172144997902289642", name="Base of Alex", players=["Alex"],
                                      over=dict(MARKERS["over"], seed=7, name="x", waypoints=[[1, 2, 3]],
                                                structures=[[1, 2, 3]], html="<script>")))
        self.assertEqual(set(got), {"at", "spawn", "over", "nether", "end"})
        for dim in maps.DIMS:
            self.assertEqual(set(got[dim]), {"portals", "beds", "allbeds"})
        text = json.dumps(got)
        for gone in ("seed", "name", "Base of", "4172144997902289642", "waypoints", "structures", "<", "Sam"):
            self.assertNotIn(gone, text)
        # Nothing but whole numbers (and the fixed keys) is left anywhere, but the names on
        # players' beds.
        for b in got["over"]["beds"]:
            b[3] = 0
        def leaves(v):
            if isinstance(v, dict):
                for x in v.values():
                    yield from leaves(x)
            elif isinstance(v, list):
                for x in v:
                    yield from leaves(x)
            else:
                yield v
        self.assertTrue(all(type(x) is int for x in leaves(got)))

    def test_duplicates_are_removed(self):
        got = maps.clean_markers({"v": 1, "over": {"portals": [[1, 2, 3], [1, 2, 3], [3, 2, 1], [1, 2, 3]],
                                                   "allbeds": [[5, 5, 5]] * 10, "beds": [[6, 6, 6, "A"]] * 3 + [[6, 6, 6, "B"]]}})
        self.assertEqual(got["over"], {"portals": [[1, 2, 3], [3, 2, 1]], "beds": [[6, 6, 6, "A"], [6, 6, 6, "B"]],
                                       "allbeds": [[5, 5, 5]]})

    def test_the_lists_are_capped(self):
        many = [[i, 64, i] for i in range(maps.MAX_MARKERS + 300)]
        named = [p + ["A"] for p in many]
        got = maps.clean_markers({"v": 1, "over": {"portals": many, "beds": named, "allbeds": [[i, 65, i] for i in range(maps.MAX_MARKERS + 300)]}, "nether": {"portals": many}})
        self.assertEqual((len(got["over"]["portals"]), len(got["over"]["beds"]), len(got["over"]["allbeds"]),
                          len(got["nether"]["portals"])), (maps.MAX_MARKERS,) * 4)

    def test_beds_only_in_the_overworld_and_no_portals_in_the_end(self):
        pts = [[1, 2, 3]]
        got = maps.clean_markers({"v": 1, **{d: {"portals": pts, "beds": [[1, 2, 3, "A"]], "allbeds": [[4, 5, 6]]} for d in maps.DIMS}})
        self.assertEqual(got["over"], {"portals": pts, "beds": [[1, 2, 3, "A"]], "allbeds": [[4, 5, 6]]})
        self.assertEqual(got["nether"], {"portals": pts, "beds": [], "allbeds": []})
        self.assertEqual(got["end"], {"portals": [], "beds": [], "allbeds": []})


class HeightNames(unittest.TestCase):
    def test_names(self):
        self.assertEqual(maps.height_object("world", "over", 0, 0), "maptiles/world/over/h/0_0.png")
        self.assertEqual(maps.height_object("my-world-2", "end", -12, 7), "maptiles/my-world-2/end/h/-12_7.png")
        self.assertEqual(maps.height_object("world", "over", 58593, -58594), "maptiles/world/over/h/58593_-58594.png")
        self.assertEqual(maps.HEIGHT_DIMS, {"overworld": "over", "the_end": "end"})      # the game's names; no Nether
        self.assertNotIn("nether", maps.HEIGHT_DIMS.values())
        self.assertLessEqual(set(maps.HEIGHT_DIMS.values()), set(maps.DIMS))

    def test_nothing_else_can_be_named(self):
        for args in (("world", "nether", 0, 0), ("world", "overworld", 0, 0), ("world", "the_end", 0, 0), ("world", "h", 0, 0),
                     ("world", "over/h", 0, 0), ("world", "over/..", 0, 0), ("world", "", 0, 0), ("world", None, 0, 0),
                     ("../x", "over", 0, 0), ("World", "over", 0, 0), ("", "over", 0, 0), ("a/b", "over", 0, 0),
                     ("world\n", "over", 0, 0), ("world", "over", "1", 0), ("world", "over", 0, "0"), ("world", "over", 1.5, 0),
                     ("world", "over", 0, None), ("world", "over", 10**6, 0), ("world", "over", 0, -10**6),
                     ("world", "over", "../0", 0), ("world", "over", 0, "0.png/../../x")):
            with self.assertRaises(AssertionError, msg=args):
                maps.height_object(*args)

    def test_a_heights_name_is_under_the_worlds_prefix_and_is_a_png_like_a_tile(self):
        # So the upload policy signed for tiles (prefix maptiles/<world>/, image/png) already covers it.
        for dim in maps.HEIGHT_DIMS.values():
            name = maps.height_object("world", dim, -3, 4)
            self.assertTrue(name.startswith(maps.PREFIX + "world/") and name.endswith(".png"), name)
            self.assertRegex(name, r"^maptiles/world/(over|end)/h/-?[0-9]{1,6}_-?[0-9]{1,6}\.png$")
            self.assertNotEqual(name, maps.tile_object("world", dim, 0, -3, 4))
        a = load_agent()
        for dim in maps.HEIGHT_DIMS.values():                       # and the agent uploads exactly these names
            self.assertTrue(a.MAP_FILE_RE.fullmatch(maps.height_object("world", dim, -3, 4)[len("maptiles/world/"):]))


class HeightAt(unittest.TestCase):
    """maps.height_at: the y a pin gets, read from a file the VM uploaded."""

    def test_the_test_heights_tile_is_a_tile(self):
        for data in (HEIGHTS, HEIGHTS_2, heights_png()):
            self.assertTrue(maps.is_tile(data))
        kinds, pos = [], 8
        while pos < len(HEIGHTS):
            size, kind = struct.unpack_from(">I4s", HEIGHTS, pos)
            kinds.append(kind)
            pos += 12 + size
        self.assertEqual(kinds, [b"IHDR", b"IDAT", b"IEND"])
        raw = zlib.decompress(HEIGHTS[41:41 + struct.unpack_from(">I", HEIGHTS, 33)[0]])
        self.assertEqual((len(raw), raw[0], {raw[r * 2049] for r in range(1, 512)}), (512 * 2049, 0, {2}))

    def test_the_height_of_a_block(self):
        want = {(10, 20): 74, (10, 21): 75, (10, 22): 75, (11, 20): -3, (0, 0): -64, (511, 511): 319, (300, 7): 0}
        for (x, z), y in want.items():
            self.assertEqual(maps.height_at(HEIGHTS, x, z), y, (x, z))
            self.assertEqual(maps.height_at(bytearray(HEIGHTS), x, z), y, (x, z))
        self.assertEqual(maps.height_at(HEIGHTS_2, 511, 5), 201)
        self.assertEqual(maps.HEIGHT_BASE, 2048)
        ends = heights_png({(0, 0): -2048, (1, 0): 4096, (2, 0): 63487, (0, 511): -2048, (511, 0): 255, (511, 1): 256, (511, 2): -1})
        self.assertEqual([maps.height_at(ends, x, z) for x, z in ((0, 0), (1, 0), (2, 0), (0, 511), (511, 0), (511, 1), (511, 2))],
                         [-2048, 4096, 63487, -2048, 255, 256, -1])

    def test_none_where_nothing_is_drawn(self):
        for x, z in ((9, 20), (12, 20), (10, 19), (10, 23), (1, 0), (0, 1), (510, 511), (511, 510), (256, 256)):
            self.assertIsNone(maps.height_at(HEIGHTS, x, z), (x, z))
        self.assertIsNone(maps.height_at(heights_png(), 0, 0))
        # Only a pixel that is fully there counts: any other alpha is "nothing drawn", whatever red and green say.
        odd = heights_png({(0, 0): (8, 74, 0, 0), (1, 0): (8, 74, 0, 254), (2, 0): (8, 74, 0, 1), (3, 0): (8, 74, 0, 255),
                           (4, 0): (8, 74, 99, 255)})
        self.assertEqual([maps.height_at(odd, x, 0) for x in range(5)], [None, None, None, 74, 74])

    def test_only_a_pixel_inside_the_tile(self):
        for x, z in ((-1, 0), (0, -1), (512, 0), (0, 512), (-512, -512), (10**9, 10), (10, -10**9), (2**63, 0)):
            self.assertIsNone(maps.height_at(HEIGHTS, x, z), (x, z))

    def test_a_picture_tile_and_other_pictures_give_nothing(self):
        for name, data in {"a picture tile": TILE, "another": TILE_2, "256 wide": png(width=256), "1x1": png(1, 1),
                           "RGB": png(colour=2), "16-bit": png(depth=16), "interlaced": png(interlace=1)}.items():
            self.assertIsNone(maps.height_at(data, 0, 0), name)

    def test_damaged_and_hostile_files_give_nothing_and_never_raise(self):
        n = struct.unpack_from(">I", HEIGHTS, 33)[0]
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><script>alert(1)</script></svg>'
        bomb = (HEIGHTS[:33] + chunk(b"IDAT", zlib.compress(bytes(60_000_000), 9)) + HEIGHTS[-12:])
        self.assertTrue(maps.is_tile(bomb))                         # small, and a tile by its header: it would be fetched
        self.assertLess(len(bomb), 100_000)
        bad = {
            "empty": b"", "not a PNG": b"GIF89a" + bytes(200), "svg": svg + bytes(100), "json": json.dumps(index()).encode(),
            "truncated": HEIGHTS[:-12], "half": HEIGHTS[:len(HEIGHTS) // 2], "header only": HEIGHTS[:33],
            "header and end": HEIGHTS[:33] + HEIGHTS[-12:], "trailing junk": HEIGHTS + b"<script>",
            "pixel data cut short": HEIGHTS[:41 + n // 2] + HEIGHTS[-12:],
            "a length past the end": HEIGHTS[:33] + struct.pack(">I", 2**32 - 1) + HEIGHTS[37:],
            "a length of the whole file": HEIGHTS[:33] + struct.pack(">I", len(HEIGHTS)) + HEIGHTS[37:],
            "a length of nothing": HEIGHTS[:33] + struct.pack(">I", 0) + HEIGHTS[37:],
            "not zlib": HEIGHTS[:33] + chunk(b"IDAT", bytes(range(256)) * 4) + HEIGHTS[-12:],
            "no pixel data": HEIGHTS[:33] + chunk(b"IDAT", b"") + HEIGHTS[-12:],
            "a comment before the pixel data": heights_png({(0, 0): 74}, extra=chunk(b"tEXt", b"Comment\0hello")),
            "pixel data in two chunks": heights_png({(0, 0): 74}, parts=2),
            "pixel data in many chunks": heights_png({(0, 0): 74}, parts=7),
            "first row filtered up": heights_png({(0, 0): 74}, first=2), "first row filtered sub": heights_png({(0, 0): 74}, first=1),
            "rows not filtered": heights_png({(0, 0): 74}, rest=0), "rows filtered sub": heights_png({(0, 0): 74}, rest=1),
            "rows filtered average": heights_png({(0, 0): 74}, rest=3), "rows filtered paeth": heights_png({(0, 0): 74}, rest=4),
            "a filter that is none": heights_png({(0, 0): 74}, rest=200),
            "one row short": heights_png({(0, 0): 74}, rows=511), "one row": heights_png({(0, 0): 74}, rows=1),
            "a bomb": bomb,
        }
        for name, data in bad.items():
            for x, z in ((0, 0), (511, 511), (10, 20)):
                self.assertIsNone(maps.height_at(data, x, z), name)
        for other in (None, "", HEIGHTS.decode("latin-1"), 5, [HEIGHTS], {"data": HEIGHTS}, memoryview(HEIGHTS)):
            self.assertIsNone(maps.height_at(other, 0, 0))

    def test_what_follows_the_last_row_is_never_read(self):
        """Every row is there, and then the stream goes on (or its checksum is cut off). Nothing
        past one tile's worth is inflated, and the answer is a height of the rows or nothing."""
        n = struct.unpack_from(">I", HEIGHTS, 33)[0]
        for name, data in {"more after the rows": heights_png({(10, 20): 74}, pad=b"<script>" * 1000),
                           "a great deal more": heights_png({(10, 20): 74}, pad=bytes(30_000_000)),
                           "the checksum cut off": HEIGHTS[:33] + chunk(b"IDAT", HEIGHTS[41:41 + n - 1]) + HEIGHTS[-12:]}.items():
            self.assertTrue(maps.is_tile(data), name)
            self.assertIn(maps.height_at(data, 10, 20), (None, 74), name)
            self.assertIsNone(maps.height_at(data, 9, 20), name)

    def test_a_bomb_is_never_inflated_past_one_tile(self):
        seen = []
        real = zlib.decompressobj

        class Watched:
            def __init__(self):
                self.d = real()

            def decompress(self, data, most=0):
                out = self.d.decompress(data, most)
                seen.append((most, len(out)))
                return out

            eof = property(lambda self: self.d.eof)
            unused_data = property(lambda self: self.d.unused_data)
        maps.zlib.decompressobj = Watched
        self.addCleanup(setattr, maps.zlib, "decompressobj", real)
        bomb = HEIGHTS[:33] + chunk(b"IDAT", zlib.compress(bytes(60_000_000), 9)) + HEIGHTS[-12:]
        self.assertIsNone(maps.height_at(bomb, 0, 0))
        self.assertEqual(seen, [(512 * 2049, 512 * 2049)])
        self.assertNotIn("zlib.decompress(", open(os.path.join(FUNCTIONS, "maps.py")).read())     # never the unbounded call

    def test_reading_is_quick_enough_to_do_on_a_request(self):
        began = time.monotonic()
        for i in range(50):
            maps.height_at(HEIGHTS, 511, 511)
        self.assertLess(time.monotonic() - began, 5)


class IsTile(unittest.TestCase):
    def test_a_real_tile_is_accepted(self):
        self.assertTrue(maps.is_tile(TILE))
        self.assertTrue(maps.is_tile(bytearray(TILE_2)))
        self.assertTrue(maps.is_tile(png(extra=chunk(b"tEXt", b"Comment\0hello"))))

    def test_the_test_png_is_a_real_one(self):
        # So "accepted" above means something: signature, chunk order, checksums and pixel data.
        self.assertEqual(TILE[:8], b"\x89PNG\r\n\x1a\n")
        pos, kinds, data = 8, [], b""
        while pos < len(TILE):
            size, kind = struct.unpack_from(">I4s", TILE, pos)
            body = TILE[pos + 8:pos + 8 + size]
            self.assertEqual(struct.unpack_from(">I", TILE, pos + 8 + size)[0], zlib.crc32(kind + body))
            kinds.append(kind)
            data += body if kind == b"IDAT" else b""
            pos += 12 + size
        self.assertEqual(kinds, [b"IHDR", b"IDAT", b"IEND"])
        self.assertEqual(len(zlib.decompress(data)), 512 * (1 + 512 * 4))

    def test_other_pictures_are_refused(self):
        for name, data in {
            "256 wide": png(width=256), "256 high": png(height=256), "1024": png(1024, 1024), "1x1": png(1, 1),
            "RGB": png(colour=2), "grey": png(colour=0), "grey+alpha": png(colour=4), "palette": png(colour=3),
            "16-bit": png(depth=16), "interlaced": png(interlace=1),
        }.items():
            self.assertFalse(maps.is_tile(data), name)

    def test_damaged_and_foreign_bodies_are_refused(self):
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><script>alert(1)</script></svg>'
        html = b"<!DOCTYPE html><html><body><script>alert(document.cookie)</script></body></html>"
        for name, data in {
            "truncated": TILE[:-12], "half": TILE[:len(TILE) // 2], "header only": TILE[:33], "signature only": TILE[:8],
            "empty": b"", "trailing junk": TILE + b"<script>", "trailing newline": TILE + b"\n",
            "no signature": TILE[8:], "wrong signature": b"\x89PNG\n\n\x1a\n" + TILE[8:], "jpeg": b"\xff\xd8\xff\xe0" + b"\0" * 200,
            "gif": b"GIF89a" + b"\0" * 200, "html": html, "svg": svg, "html, padded": html + b" " * 400,
            "html then a tile": html + TILE, "svg then a tile": svg + TILE,
            "first chunk not IHDR": TILE[:8] + chunk(b"tEXt", b"a\0b") + TILE[8:],
            "json": json.dumps(index()).encode(),
        }.items():
            self.assertFalse(maps.is_tile(data), name)
        for other in (None, "", TILE.decode("latin-1"), 5, [TILE], {"data": TILE}):
            self.assertFalse(maps.is_tile(other))

    def test_too_large_is_refused(self):
        def padded(total):
            return png(extra=chunk(b"tEXt", b"p\0" + b"x" * (total - len(TILE) - 14)))
        at_limit, over = padded(maps.MAX_TILE_BYTES), padded(maps.MAX_TILE_BYTES + 1)
        self.assertEqual((len(at_limit), len(over)), (maps.MAX_TILE_BYTES, maps.MAX_TILE_BYTES + 1))
        self.assertTrue(maps.is_tile(at_limit))
        self.assertFalse(maps.is_tile(over))


def block_png(lines=b"000000\n6fa544 grass_block\n7f7f7f", before=b"", after=b"", parts=1, tail=b"", kind=b"mcBk"):
    """A "which block" tile as the renderer writes one: a tile whose pixel data is followed by a
    chunk holding the list. The other arguments damage it."""
    body = zlib.compress((b"\0" + bytes(512 * 4)) * 512, 9)
    step = -(-len(body) // parts)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 512, 512, 8, 6, 0, 0, 0)) + before
            + b"".join(chunk(b"IDAT", body[i:i + step]) for i in range(0, len(body), step))
            + (chunk(kind, lines) if lines is not None else b"") + after + chunk(b"IEND", b"") + tail)


BLOCK_TILE = block_png()


class BlockNames(unittest.TestCase):
    """A "which block" tile: served only if it is exactly what the renderer may write."""

    def test_a_good_one(self):
        self.assertEqual(maps.block_names(BLOCK_TILE), [b"000000", b"6fa544 grass_block", b"7f7f7f"])
        self.assertTrue(maps.is_block_tile(BLOCK_TILE))
        self.assertTrue(maps.is_tile(BLOCK_TILE))
        self.assertTrue(maps.is_block_tile(block_png(b"000000")))
        self.assertTrue(maps.is_block_tile(block_png(b"ffffff " + b"a" * 48)))
        self.assertTrue(maps.is_block_tile(block_png(b"\n".join([b"00ff00 x_9"] * maps.BLOCK_NAMES))))

    def test_a_tile_that_names_a_bed_or_a_respawn_anchor_is_not_served(self):
        # Friends are served these tiles and are never told where people sleep. The renderer does
        # not write such a name (tests/test_map.py); a file that has one is not the renderer's.
        for name in (b"red_bed", b"bed", b"light_blue_bed", b"respawn_anchor", b"x_bed"):
            for lines in (b"000000\na02722 " + name, b"000000\na02722 " + name + b"\n7f7f7f stone", b"a02722 " + name):
                self.assertFalse(maps.is_block_tile(block_png(lines)), lines)
        for name in (b"bedrock", b"red_wool", b"seabed", b"bed_frame", b"respawn_anchors", b"my_respawn_anchor"):
            self.assertTrue(maps.is_block_tile(block_png(b"000000\na02722 " + name)), name)

    def test_the_index_of_a_world_at_the_renderers_limit_fits_the_upload(self):
        # Each level-0 tile now has two entries. Three dimensions of as many regions as the renderer
        # draws (4,000 each, in one piece, far from the origin) must still be well under the 1 MB
        # an uploaded index may be.
        side = 64
        keys = [(x + 20000, z - 20000) for x in range(side) for z in range(side)][:4000]
        tiles = {str(lv): {f"{x >> lv}_{z >> lv}": 4294967295 for x, z in keys} for lv in range(4)}
        doc = {"v": 1, "at": 1800000000, "left": 0, "dims": {d: {"at": 1800000000, "tiles": tiles, "bv": 2, "blocks": tiles["0"]} for d in ("over", "nether", "end")}}
        size = len(json.dumps(doc, separators=(",", ":")))
        self.assertLess(size, maps.MAX_JSON_BYTES * 0.75, size)
        cleaned = maps.clean_index(doc)
        self.assertEqual(len(cleaned["dims"]["over"]["blocks"]), 4000)
        self.assertLessEqual(4000, maps.MAX_TILES)

    def test_a_picture_tile_is_not_one(self):
        for data in (TILE, TILE_2, HEIGHTS, None, b"", b"x" * 100, "text"):
            self.assertIsNone(maps.block_names(data))
            self.assertFalse(maps.is_block_tile(data))

    def test_any_other_shape_of_file_is_refused(self):
        for name, data in (("no list", block_png(None)), ("the list first", block_png(before=chunk(b"mcBk", b"000000"))),
                           ("a chunk before the pixels", block_png(before=chunk(b"tEXt", b"a\0b"))),
                           ("two chunks of pixels", block_png(parts=2)),
                           ("a chunk after the list", block_png(after=chunk(b"tEXt", b"a\0b"))),
                           ("two lists", block_png(after=chunk(b"mcBk", b"000000"))),
                           ("bytes after the end", block_png(tail=b"x")), ("another kind of chunk", block_png(kind=b"tEXt")),
                           ("cut short", BLOCK_TILE[:-20]), ("cut in the list", BLOCK_TILE[:-30] + BLOCK_TILE[-12:])):
            self.assertIsNone(maps.block_names(data), name)

    def test_every_line_is_a_colour_and_at_most_one_plain_name(self):
        bad = (b"", b"00000", b"0000000", b"00000g", b"FFFFFF", b"000000 ", b"000000  x", b" 000000", b"000000 X", b"000000 a b",
               b"000000 a-b", b"000000 a.b", b"000000 a:b", b"000000 a/b", b"000000 <b>", b"000000 a\r", b"000000\r",
               b"000000 " + b"a" * 49, b"000000 \xc3\xa9", b"000000 a\0", b"000000\tx", b"000000 minecraft:stone", b"#000000",
               b"000000 a\n", b"\n000000", b"000000\n\n000000")
        for line in bad:
            self.assertIsNone(maps.block_names(block_png(b"000000\n" + line)), line)
            self.assertIsNone(maps.block_names(block_png(line)), line)
        self.assertIsNone(maps.block_names(block_png(b"\n".join([b"000000"] * (maps.BLOCK_NAMES + 1)))))

    def test_names(self):
        self.assertEqual(maps.block_object("world", "over", 0, 0), "maptiles/world/over/b/0_0.png")
        self.assertEqual(maps.block_object("my-world", "nether", -12, 999999, live=True), "maptiles/my-world/live/nether/b/-12_999999.png")
        a = load_agent()
        for dim in maps.DIMS:
            self.assertTrue(a.MAP_FILE_RE.fullmatch(maps.block_object("world", dim, -3, 4)[len("maptiles/world/"):]))
        for world, dim, x, z in (("../x", "over", 0, 0), ("world", "sky", 0, 0), ("world", "over", 10**6, 0), ("world", "over", "0", 0),
                                 ("world", "over", 0, 1.5), ("World", "over", 0, 0)):
            with self.assertRaises(AssertionError):
                maps.block_object(world, dim, x, z)

    def test_the_request_and_the_index(self):
        ask = lambda **over: maps.tile_request({"d": "over", "l": "b", "x": "0", "z": "0", "v": "7", **over})   # noqa: E731
        self.assertEqual(ask(), ("over", "b", 0, 0, 7))
        self.assertEqual(ask(d="nether", x="-3", z="4", v="x"), ("nether", "b", -3, 4, None))
        for lv in ("B", "bb", "b ", "b0", "0b", "h", "block", ""):
            self.assertIsNone(ask(l=lv), lv)
        dims = {"over": {"at": 5, "tiles": {"0": {"0_0": 7, "-1_2": 9}}, "bv": 2, "blocks": {
            "0_0": 11, "-1_2": 2**32, "9_9": 3, "0_0 ": 4, "x": 5, 1: 6}},
            "nether": {"at": 5, "tiles": {"0": {"0_0": 4}}, "bv": 2, "blocks": {"0_0": "12"}},
            "end": {"at": 5, "tiles": {"0": {"0_0": 4}}, "bv": 2, "blocks": [1, 2]}}
        got = maps.clean_index(index(dims))
        self.assertEqual(got["dims"]["over"]["blocks"], {"0_0": 11, "-1_2": 2**32})     # only beside a level-0 tile that is there
        self.assertNotIn("blocks", got["dims"]["nether"])                                 # a version is a whole number
        self.assertNotIn("blocks", got["dims"]["end"])
        # tiles of another format (an earlier renderer's, which named beds) are not listed at all
        for bv in (None, 1, 3, "2", True, 2.5):
            doc = {"over": {"at": 5, "tiles": {"0": {"0_0": 7}}, "blocks": {"0_0": 11}}}
            if bv is not None:
                doc["over"]["bv"] = bv
            self.assertNotIn("blocks", maps.clean_index(index(doc))["dims"]["over"], bv)
        for bad in (-1, 2**32 + 1, 1.5, True, None, "7", [7]):
            self.assertNotIn("blocks", maps.clean_index(index({"over": {"at": 5, "tiles": {"0": {"0_0": 7}}, "bv": 2, "blocks": {"0_0": bad}}}))["dims"]["over"])
        self.assertEqual(maps.tile_version(got, "over", maps.BLOCKS, 0, 0), 11)
        self.assertEqual(maps.tile_version(got, "over", 0, 0, 0), 7)
        self.assertIsNone(maps.tile_version(got, "over", maps.BLOCKS, 9, 9))
        self.assertIsNone(maps.tile_version(got, "nether", maps.BLOCKS, 0, 0))
        self.assertIsNone(maps.tile_version(None, "over", maps.BLOCKS, 0, 0))
        view = maps.view(got, None, False)
        self.assertEqual(view["dims"]["over"]["blocks"], {"0_0": 11, "-1_2": 2**32})
        self.assertEqual(sorted(view["dims"]["nether"]), ["at", "tiles"])


class TileRequest(unittest.TestCase):
    GOOD = {"d": "over", "l": "0", "x": "0", "z": "0", "v": "7"}

    def ask(self, **over):
        args = dict(self.GOOD, **over)
        return maps.tile_request({k: v for k, v in args.items() if v is not None})

    def test_good_requests(self):
        self.assertEqual(self.ask(), ("over", 0, 0, 0, 7))
        self.assertEqual(self.ask(d="nether", l="3", x="-12", z="999999", v="4294967295"), ("nether", 3, -12, 999999, 4294967295))
        self.assertEqual(self.ask(d="end", l="2", x="-999999", z="5"), ("end", 2, -999999, 5, 7))
        for dim in maps.DIMS:
            for level in range(maps.MAX_LEVEL + 1):
                self.assertEqual(self.ask(d=dim, l=str(level))[:2], (dim, level))

    def test_the_version_is_optional_and_never_trusted(self):
        for v in (None, "", "x", "-1", "1.5", "7 ", "12345678901", "0x7", "7\n", ["7"], 7):
            self.assertEqual(self.ask(v=v), ("over", 0, 0, 0, None), v)

    def test_only_the_fixed_dimensions_and_levels(self):
        for d in (None, "", "overworld", "Over", "OVER", "over ", "over\n", "sky", "..", "../exports", "over/..",
                  "over/0", "over%2f..", "the_end", "minecraft:overworld", ["over"], 0):
            self.assertIsNone(self.ask(d=d), d)
        for lv in (None, "", "4", "-1", "00", "01", "0.0", "1e0", " 1", "1 ", "1\n", "y64", "..", "٣", 0, 1, ["0"]):
            self.assertIsNone(self.ask(l=lv), lv)

    def test_only_whole_numbers(self):
        bad = (None, "", "1.5", "1.0", "1e3", "0x10", "+1", "--1", "- 1", " 1", "1 ", "1\n", "1_2", "../1", "1/..", "..",
               "1.png", "%31", "1234567", "-1234567", "99999999999999999999", "١", "NaN", "inf", "true", 1, 1.0, ["1"])
        for n in bad:
            self.assertIsNone(self.ask(x=n), n)
            self.assertIsNone(self.ask(z=n), n)

    def test_whatever_passes_names_one_object_in_the_worlds_folder(self):
        dim, level, x, z, _ = self.ask(x="-999999", z="999999", l="3", d="end")
        self.assertEqual(maps.tile_object("world", dim, level, x, z), "maptiles/world/end/3/-999999_999999.png")

    def test_extra_arguments_are_ignored(self):
        self.assertEqual(maps.tile_request(dict(self.GOOD, world="other", key="exports/x.zip", o="maptiles/../x")),
                         ("over", 0, 0, 0, 7))
        self.assertIsNone(maps.tile_request({}))


class View(unittest.TestCase):
    def setUp(self):
        self.index = maps.clean_index(index())
        self.markers = maps.clean_markers(MARKERS)

    def test_friends_get_no_beds_key_at_all(self):
        got = maps.view(self.index, self.markers, beds=False)
        self.assertNotIn("beds", set(keys_of(got)))
        self.assertNotIn("allbeds", set(keys_of(got)))
        self.assertNotIn("beds", json.dumps(got))
        for gone in ("12, 65, 40", "30, 64, 50", "Alex"):
            self.assertNotIn(gone, json.dumps(got))
        self.assertEqual(got["markers"], {"over": {"portals": [[100, 70, -200]]}, "nether": {"portals": [[12, 80, -25]]}})

    def test_staff_get_beds(self):
        got = maps.view(self.index, self.markers, beds=True)
        self.assertEqual(got["markers"], {"over": OVER_STAFF, "nether": NETHER_STAFF})

    def test_the_rest_is_the_same_for_everyone(self):
        friend, staff = maps.view(self.index, self.markers, False), maps.view(self.index, self.markers, True)
        for k in ("at", "left", "tile", "levels", "dims", "spawn"):
            self.assertEqual(friend[k], staff[k], k)
        self.assertEqual(set(friend), {"at", "left", "tile", "levels", "dims", "spawn", "markers"})
        self.assertEqual((friend["tile"], friend["levels"], friend["spawn"], friend["at"], friend["left"]),
                         (512, 3, {"x": 8, "y": 64, "z": -24}, 1700000000, 3))
        self.assertEqual(friend["dims"]["over"], {"at": 1700000000, "tiles": self.index["dims"]["over"]["tiles"]})

    def test_only_dimensions_that_have_a_map(self):
        for beds in (False, True):
            got = maps.view(self.index, self.markers, beds)
            self.assertEqual(set(got["dims"]), {"over", "nether"})
            self.assertEqual(set(got["markers"]), {"over", "nether"})   # the end has markers but no tiles
        only = maps.clean_index(index({"nether": {"tiles": {"0": {"0_0": 1}}}}))
        got = maps.view(only, self.markers, True)
        self.assertEqual((set(got["dims"]), got["markers"]), ({"nether"}, {"nether": NETHER_STAFF}))

    def test_without_markers(self):
        for beds in (False, True):
            got = maps.view(self.index, None, beds)
            self.assertEqual((got["spawn"], got["markers"]), (None, {}))
            self.assertEqual(set(got["dims"]), {"over", "nether"})


# --------------------------------------------------------------------------
# The page
# --------------------------------------------------------------------------

SECOND = {"v": 1, "rev": 3, "world": "world", "delete": [],
          "worlds": {n: {"seed": "", "mode": "survival", "difficulty": "normal", "level_type": "normal",
                         "hardcore": False, "created": 0} for n in ("world", "second")},
          "players": [{"name": "OwnerName", "op": True}, {"name": "Friend_1", "op": False}, {"name": "Steve_2", "op": False}]}


class Compute(FakeCompute):
    """FakeCompute, plus the guest attribute mc/pos and a way to make a metadata write fail."""

    pos = None
    fail_metadata_key = None

    def __call__(self, method, url, timeout=15, **kw):
        if url.endswith("/setMetadata") and self.fail_metadata_key and any(
                i.get("key") == self.fail_metadata_key and i not in self.inst["metadata"]["items"]
                for i in kw["json"]["items"]):
            self.calls.append((method, "/setMetadata (refused)", kw.get("json")))
            raise self.main.ComputeError("setMetadata: HTTP 412")
        try:
            out = super().__call__(method, url, timeout, **kw)
        except self.main.NotFound:
            if "/getGuestAttributes" not in url or self.pos is None:
                raise
            out = {"queryValue": {"items": []}}
        if "/getGuestAttributes" in url and self.pos is not None:
            out["queryValue"]["items"].append({"namespace": "mc", "key": "pos", "value":
                                               self.pos if isinstance(self.pos, str) else json.dumps(self.pos)})
        return out

    def meta(self, key):
        return {i["key"]: i["value"] for i in self.inst["metadata"]["items"]}.get(key)

    def wrote(self, key):
        """How many setMetadata calls carried a new value for `key`."""
        n, last = 0, None
        for method, tail, body in self.calls:
            if tail == "/setMetadata":
                value = {i["key"]: i["value"] for i in body["items"]}.get(key)
                n += value is not None and value != last
                last = value
        return n


class PageBase(unittest.TestCase):
    env = {"MODERATOR_EMAILS": MOD_EMAIL, "EXPORT_BUCKET": BUCKET, "PAGE_SA": SA}
    WHO = {"friend": None, "moderator": MOD_EMAIL, "owner": OWNER_EMAIL}
    SETTINGS = ("SHOW_POSITIONS_TO_FRIENDS", "SHOW_ONLINE_NAMES_TO_FRIENDS", "MAX_STARTS_PER_HOUR")

    def setUp(self):
        self.load()

    def load(self, status="TERMINATED", **env):
        for k in list(self.env) + list(self.SETTINGS):
            os.environ.pop(k, None)
        self.addCleanup(lambda: [os.environ.pop(k, None) for k in list(self.env) + list(self.SETTINGS) + list(env)])
        self.main = load_main(**{**self.env, **env})
        main = self.main
        self.ping = None
        main.ping_cached = lambda host, port: self.ping
        main.kick_logs = main.kick_backup = lambda: None
        self.signed = []
        main.sign_blob = lambda payload: self.signed.append(payload) or b"\xab\xcd"
        self.api = Compute(main, status=status)
        self.api.inst["metadata"]["items"].append({"key": "mc-config", "value": json.dumps(SECOND)})
        main._api = self.api
        # The exports bucket, as the page reads it: a dict, and a list of every read.
        self.bucket = {"maptiles/world/map.json": json.dumps(index()).encode(),
                       "maptiles/world/markers.json": json.dumps(MARKERS).encode(),
                       "maptiles/world/over/0/0_0.png": TILE, "maptiles/world/over/0/-1_2.png": TILE_2,
                       "maptiles/world/over/0/5_5.png": TILE, "maptiles/world/over/1/0_0.png": TILE,
                       "maptiles/world/nether/0/0_0.png": TILE}
        self.reads = []

        def gcs_bytes(name, limit):
            self.reads.append(name)
            data = self.bucket.get(name)
            return data if data is not None and len(data) <= limit else None
        main._gcs_bytes = gcs_bytes
        main._authed = lambda: self.fail("the map went to the network")
        # Nothing is kept from another test (the module is loaded fresh, but be sure of it).
        main._map_docs.clear()
        main._map_tiles.clear()
        main._map_fetches.clear()
        main._map_tile_bytes[0] = 0
        self.assertEqual(main._pos_cache, [None])

    def request(self, method, path, role="friend", key=KEY, args=None, body=None):
        email = self.WHO[role]
        return self.main.page(FakeRequest(method, path, key, body, args=args,
                                          gtoken=id_token(email=email) if email else None))

    def get(self, path, role="friend", **kw):
        out, code, headers = self.request("GET", path, role, **kw)
        return code, json.loads(out)

    def post(self, path, role="friend", body=None):
        out, code, headers = self.request("POST", path, role, body=body)
        return code, json.loads(out)

    def tile(self, role="friend", key=KEY, **over):
        args = {"d": "over", "l": "0", "x": "0", "z": "0", "v": "7", **over}
        return self.request("GET", "/api/map/tile", role, key, args={k: v for k, v in args.items() if v is not None})

    def tile_reads(self):
        return [n for n in self.reads if n.endswith(".png")]


class BlockTiles(PageBase):
    """GET /api/map/tile?l=b: the "which block" tile beside a level-0 tile."""

    def setUp(self):
        super().setUp()
        dims = {"over": {"at": 1700000000, "tiles": {"0": {"0_0": 7, "-1_2": 9, "5_5": 1}, "1": {"0_0": 8}},
                         "bv": 2, "blocks": {"0_0": 21, "-1_2": 22, "5_5": 23, "8_8": 24}},
                "nether": {"at": 1699999999, "tiles": {"0": {"0_0": 4}}}}
        self.bucket.update({"maptiles/world/map.json": json.dumps(index(dims)).encode(),
                            "maptiles/world/over/b/0_0.png": BLOCK_TILE,
                            "maptiles/world/over/b/-1_2.png": TILE,                        # a picture where a list should be
                            "maptiles/world/over/b/5_5.png": block_png(b"000000 <script>"),
                            "maptiles/world/over/b/8_8.png": BLOCK_TILE, "maptiles/world/nether/b/0_0.png": BLOCK_TILE})

    def test_a_good_one_is_served_like_a_tile(self):
        for role in ROLES:
            out, code, headers = self.tile(role, l="b", v="21")
            self.assertEqual((code, out), (200, BLOCK_TILE), role)
            self.assertEqual((headers["Content-Type"], headers["X-Content-Type-Options"]), ("image/png", "nosniff"))
            self.assertEqual(headers["Cache-Control"], "private, max-age=31536000, immutable")
        self.assertEqual(self.tile(l="b", v="20")[2]["Cache-Control"], "private, no-store")
        self.assertEqual(self.tile_reads(), ["maptiles/world/over/b/0_0.png"])              # read once, then kept
        self.assertEqual(self.tile()[0], TILE)                                              # the picture tile is another thing
        self.assertEqual(self.tile(l="b", v="21", key=None)[1], 404)

    def test_what_is_not_a_which_block_tile_is_never_served(self):
        for over in ({"x": "-1", "z": "2", "v": "22"}, {"x": "5", "z": "5", "v": "23"}):
            out, code, headers = self.tile(l="b", **over)
            self.assertEqual((code, json.loads(out), headers["Content-Type"]), (404, NOT_FOUND, "application/json"), over)

    def test_one_the_index_does_not_name_is_never_fetched(self):
        for over in ({"x": "8", "z": "8", "v": "24"},          # in "blocks", but there is no tile 8_8
                     {"d": "nether"}, {"x": "9", "z": "9"}, {"d": "end"}):
            out, code, _ = self.tile(l="b", **over)
            self.assertEqual((code, json.loads(out)), (404, NOT_FOUND), over)
        self.assertEqual(self.tile_reads(), [])

    def test_a_friend_who_may_not_see_the_map_gets_nothing(self):
        self.main.PERMS["map.view"] = "moderator"
        self.assertEqual(self.tile("friend", l="b", v="21")[1], 404)
        self.assertEqual(self.tile("moderator", l="b", v="21")[1], 200)

    def test_a_live_pass_tile_is_served_only_as_the_version_the_index_names(self):
        newer = block_png(b"000000\n7d7d7d stone")
        dims = {"over": {"at": 1700000900, "tiles": {"0": {"0_0": 7}}, "bv": 2, "blocks": {"0_0": zlib.crc32(newer)}}}
        self.bucket["maptiles/world/live/map.json"] = json.dumps(index(dims, at=1700000900)).encode()
        self.bucket["maptiles/world/live/over/b/0_0.png"] = newer
        out, code, _ = self.tile(l="b", v=str(zlib.crc32(newer)))
        self.assertEqual((code, out), (200, newer))
        self.main._map_tiles.clear()
        self.bucket["maptiles/world/live/over/b/0_0.png"] = BLOCK_TILE                       # not the version the index names
        self.assertEqual(self.tile(l="b", v=str(zlib.crc32(newer)))[1], 404)


class MapRoutes(PageBase):
    def test_no_key_or_a_wrong_key_is_the_same_404_as_an_unknown_route(self):
        unknown = self.request("GET", "/api/no-such-thing")
        self.assertEqual((unknown[1], json.loads(unknown[0])), (404, NOT_FOUND))
        args = {"d": "over", "l": "0", "x": "0", "z": "0", "v": "7"}
        for path in ("/api/map", "/api/map/tile"):
            for key in (None, "", "wrong", KEY + "x", KEY[:-1], KEY.upper(), "x" * 300):
                for role in ROLES:   # a Google sign-in is nothing without the key
                    self.assertEqual(self.request("GET", path, role, key, args=args), unknown, (path, key, role))
            # ... and so are bad arguments without the key: nothing is looked at.
            self.assertEqual(self.request("GET", path, key=None, args={"d": "../x"}), unknown)
        self.assertEqual(self.reads, [])
        self.assertEqual(sys.modules["google.auth.jwt"].calls, [])
        self.assertEqual(self.api.calls, [])

    def test_the_key_in_the_query_string_or_a_cookie_opens_nothing(self):
        args = {"d": "over", "l": "0", "x": "0", "z": "0", "v": "7", "key": KEY, "k": KEY, "X-Key": KEY}
        for path in ("/api/map", "/api/map/tile"):
            out, code, _ = self.main.page(FakeRequest("GET", path, None, args=args, cookies={"X-Key": KEY, "key": KEY}))
            self.assertEqual((code, json.loads(out)), (404, NOT_FOUND))
        self.assertEqual(self.reads, [])

    def test_only_get(self):
        for path in ("/api/map", "/api/map/tile"):
            self.assertIn(("GET", path), self.main.ROUTES)
            self.assertEqual([m for m, p in self.main.ROUTES if p == path], ["GET"])
            for method in ("POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"):
                for role in ROLES:
                    out, code, headers = self.request(method, path, role, body={},
                                                      args={"d": "over", "l": "0", "x": "0", "z": "0"})
                    self.assertEqual((code, json.loads(out)), (404, NOT_FOUND), (method, path, role))
                    self.assertEqual(headers["Cache-Control"], "private, no-store")
        self.assertEqual(self.reads, [])
        self.assertEqual(self.api.calls, [])

    def test_a_trailing_slash_is_the_same_route_and_other_paths_are_nothing(self):
        self.assertEqual(self.get("/api/map/")[0], 200)
        self.assertEqual(self.tile()[1], 200)
        for path in ("/api/map/tiles", "/api/map/tile/over/0/0_0.png", "/api/map/markers.json", "/api/map/map.json",
                     "/api/maps", "/api/map/../status", "/api/map/tile/..", "/maptiles/world/map.json", "/api/map/world"):
            out, code, _ = self.request("GET", path, "owner")
            self.assertEqual(code, 404, path)
            self.assertNotIn(b"IHDR", out if isinstance(out, bytes) else out.encode())

    def test_a_friend_gets_the_map_without_beds(self):
        code, out = self.get("/api/map", "friend")
        self.assertEqual(code, 200)
        self.assertEqual({k: out[k] for k in ("world", "world_title")}, {"world": "world", "world_title": "World"})
        self.assertNotIn("why", out)
        m = out["map"]
        self.assertEqual(m["dims"]["over"]["tiles"]["0"], {"0_0": 7, "-1_2": 9, "5_5": 1})
        self.assertEqual((m["tile"], m["levels"], m["spawn"]), (512, 3, {"x": 8, "y": 64, "z": -24}))
        self.assertEqual(m["markers"], {"over": {"portals": [[100, 70, -200]]}, "nether": {"portals": [[12, 80, -25]]}})
        self.assertNotIn("beds", set(keys_of(out)))
        self.assertNotIn("beds", json.dumps(out))
        for bed in MARKERS["over"]["beds"] + MARKERS["over"]["allbeds"]:
            self.assertNotIn(json.dumps(bed[:3])[1:-1], json.dumps(out))
        self.assertNotIn("Alex", json.dumps(out))
        self.assertEqual(out["signin"], {"state": "needed"})

    def test_a_signed_in_stranger_is_a_friend(self):
        out, code, _ = self.main.page(FakeRequest("GET", "/api/map", KEY, gtoken=id_token(email="someone@example.org")))
        self.assertEqual(code, 200)
        self.assertNotIn("beds", out)
        for bad in (id_token(sig="forged"), id_token(email=MOD_EMAIL, exp=int(time.time()) - 60), "junk"):
            out, code, _ = self.main.page(FakeRequest("GET", "/api/map", KEY, gtoken=bad))
            self.assertEqual(code, 200)
            self.assertNotIn("beds", out)

    def test_staff_get_beds(self):
        for role in ("moderator", "owner"):
            code, out = self.get("/api/map", role)
            self.assertEqual(code, 200)
            self.assertEqual(out["map"]["markers"], {"over": OVER_STAFF, "nether": NETHER_STAFF}, role)

    def test_the_answer_is_json_with_the_security_headers_and_never_cached(self):
        for role in ROLES:
            out, code, headers = self.request("GET", "/api/map", role)
            self.assertEqual((code, headers["Content-Type"], headers["Cache-Control"]),
                             (200, "application/json", "private, no-store"))
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(headers["Content-Security-Policy"], self.main.CSP)

    def test_only_the_two_documents_are_read_and_they_are_reused(self):
        self.get("/api/map")
        self.assertEqual(self.reads, ["maptiles/world/map.json", "maptiles/world/markers.json", "maptiles/world/live/map.json"])
        for role in ROLES:
            self.get("/api/map", role)
        self.tile()
        self.assertEqual(self.reads[:3], ["maptiles/world/map.json", "maptiles/world/markers.json", "maptiles/world/live/map.json"])
        self.assertEqual(self.reads[3:], ["maptiles/world/over/0/0_0.png"])   # the documents once, then the tile
        # ... for MAP_CACHE_SECONDS, then read again.
        at, idx, mk, seen = self.main._map_docs["world"]
        self.assertEqual(seen, 0)                                     # the VM has said nothing about the map yet
        self.main._map_docs["world"] = (at - self.main.MAP_CACHE_SECONDS - 1, idx, mk, seen)
        self.bucket["maptiles/world/map.json"] = json.dumps(index({"over": {"tiles": {"0": {"3_3": 2}}}})).encode()
        code, out = self.get("/api/map")
        self.assertEqual(out["map"]["dims"], {"over": {"at": 0, "tiles": {"0": {"3_3": 2}, "1": {}, "2": {}, "3": {}}}})
        self.assertEqual(self.reads.count("maptiles/world/map.json"), 2)

    def test_the_documents_are_read_again_when_the_vm_says_the_map_has_changed(self):
        self.load(status="RUNNING")
        now = time.time()

        def poll(**guest):
            """One status poll, with this as the VM's report."""
            self.api.guest = state(now, **guest)
            self.main._guest_cache[0] = 0
            return self.get("/api/status")[1]["map"]["v"]

        def docs():
            return self.reads.count("maptiles/world/map.json"), self.reads.count("maptiles/world/markers.json")
        self.get("/api/map")
        self.assertEqual(docs(), (1, 1))
        self.assertEqual(poll(), 0)                                   # nothing has changed: the kept copy is used
        self.get("/api/map")
        self.assertEqual(docs(), (1, 1))
        self.assertEqual(poll(mapv=1_800_000_100), 1_800_000_100)     # a live pass uploaded tiles
        self.bucket["maptiles/world/map.json"] = json.dumps(index({"over": {"tiles": {"0": {"0_0": 8, "3_3": 2}}}})).encode()
        code, out = self.get("/api/map")
        self.assertEqual(docs(), (2, 2))                              # ... so both are read again, inside the 30 seconds
        self.assertEqual(out["map"]["dims"]["over"]["tiles"]["0"], {"0_0": 8, "3_3": 2})
        self.assertEqual(self.main._map_docs["world"][3], 1_800_000_100)
        for role in ROLES:                                            # and that copy is kept in its turn
            self.get("/api/map", role)
        self.assertEqual(poll(mapv=1_800_000_100), 1_800_000_100)     # the same version at the next poll: still kept
        self.get("/api/map")
        self.assertEqual(docs(), (2, 2))
        self.assertEqual(poll(mapv=1_800_000_400), 1_800_000_400)     # the next pass
        self.get("/api/map")
        self.get("/api/map")
        self.assertEqual(docs(), (3, 3))
        self.assertEqual(self.tile_reads(), [])                       # tiles are fetched one by one, as asked for

    def test_a_report_gone_stale_does_not_make_the_documents_be_read_again(self):
        self.load(status="RUNNING")
        now = time.time()
        self.api.guest = state(now, mapv=1_800_000_100)
        self.get("/api/status")
        self.get("/api/map")
        self.assertEqual(self.reads.count("maptiles/world/map.json"), 1)
        self.api.guest = state(now - self.main.STATE_FRESH - 5, mapv=1_800_000_999)   # an old report: v is 0 for the page
        self.main._guest_cache[0] = 0
        self.assertEqual(self.get("/api/status")[1]["map"]["v"], 0)
        self.assertEqual(self.main._map_live, [1_800_000_100])        # the last one seen stays
        self.get("/api/map")
        self.assertEqual(self.reads.count("maptiles/world/map.json"), 1)

    def test_the_map_routes_themselves_never_move_the_version(self):
        self.get("/api/map")
        self.tile()
        self.assertEqual(self.main._map_live, [0])
        self.assertEqual(self.main.MAP_CACHE_SECONDS, 30)

    def test_map_not_set_up(self):
        for env in ({"EXPORT_BUCKET": ""}, {"PAGE_SA": ""}, {"EXPORT_BUCKET": "", "PAGE_SA": ""}):
            self.load(**env)
            self.assertFalse(self.main.map_ready())
            for role in ROLES:
                code, out = self.get("/api/map", role)
                self.assertEqual((code, out["map"], out["why"], out["world"]), (200, None, "off", "world"), (env, role))
                out, code, headers = self.tile(role)
                self.assertEqual((code, json.loads(out)), (404, NOT_FOUND))
                self.assertNotEqual(headers["Content-Type"], "image/png")
                self.assertEqual(self.tile(role, d="../x")[1], 404)   # not even "bad request"
            self.assertEqual(self.reads, [])
            self.assertFalse(self.get("/api/status")[1]["map"]["on"])

    def test_no_map_yet(self):
        for name, stored in (("missing", None), ("empty", b""), ("not JSON", b"<html>"), ("a list", b"[1,2]"),
                             ("wrong version", json.dumps(index(v=2)).encode()),
                             ("no tiles", json.dumps(index({})).encode()),
                             ("too large", b"[" + b" " * self.main.maps.MAX_JSON_BYTES + b"]"),
                             ("deeply nested", b"[" * 100000 + b"]" * 100000)):
            self.load()
            if stored is None:
                del self.bucket["maptiles/world/map.json"]
            else:
                self.bucket["maptiles/world/map.json"] = stored
            for role in ROLES:
                code, out = self.get("/api/map", role)
                self.assertEqual((code, out["map"], out["why"]), (200, None, "none"), (name, role))
            self.assertEqual(self.reads, ["maptiles/world/map.json", "maptiles/world/live/map.json"], name)   # markers aren't read without an index
            out, code, _ = self.tile()
            self.assertEqual((code, json.loads(out)), (404, NOT_FOUND), name)
            self.assertEqual(self.tile_reads(), [], name)

    def test_markers_missing_or_broken_still_shows_the_map(self):
        for stored in (None, b"", b"{", b"[]", json.dumps({"v": 9}).encode()):
            self.load()
            if stored is None:
                del self.bucket["maptiles/world/markers.json"]
            else:
                self.bucket["maptiles/world/markers.json"] = stored
            code, out = self.get("/api/map", "owner")
            self.assertEqual((code, out["map"]["spawn"], out["map"]["markers"]), (200, None, {}))
            self.assertEqual(set(out["map"]["dims"]), {"over", "nether"})

    def test_what_the_vm_uploaded_is_cleaned_before_anyone_sees_it(self):
        self.bucket["maptiles/world/map.json"] = json.dumps(index(
            {"over": {"at": 5, "seed": 1, "tiles": {"0": {"0_0": 7, "../../exports/x": 1, "<img src=x>": 2}}}},
            seed="-4172144997902289642", note="<script>alert(1)</script>")).encode()
        self.bucket["maptiles/world/markers.json"] = json.dumps(dict(
            MARKERS, seed=5, name="Alex's base", over={"portals": [[1, 2, 3], "<b>", [1, 2, 3]], "beds": [[4, 5, 6, "<img src=x>"], [7, 8, 9, "Al ex"]],
                                                       "seed": 5})).encode()
        for role in ROLES:
            code, out = self.get("/api/map", role)
            text = json.dumps(out)
            for gone in ("seed", "4172144997902289642", "<", "exports", "Alex", "script"):
                self.assertNotIn(gone, text, (gone, role))
            self.assertEqual(out["map"]["dims"]["over"]["tiles"]["0"], {"0_0": 7})
            self.assertEqual(out["map"]["markers"]["over"]["portals"], [[1, 2, 3]])

    def test_a_cloud_failure_is_a_502_and_says_nothing(self):
        def broken(name, limit):
            raise self.main.ComputeError("GET map object: HTTP 503 bucket=exports-bkt")
        self.main._gcs_bytes = broken
        for role in ROLES:
            code, out = self.get("/api/map", role)
            self.assertEqual(code, 502)
            self.assertNotIn("exports-bkt", json.dumps(out))
            out, code, headers = self.tile(role)
            self.assertEqual(code, 502)
            self.assertNotIn("exports-bkt", out)
            self.assertEqual((headers["Content-Type"], headers["Cache-Control"]), ("application/json", "private, no-store"))


class Tiles(PageBase):
    def test_a_good_tile(self):
        for role in ROLES:
            out, code, headers = self.tile(role)
            self.assertEqual((code, out), (200, TILE), role)
            self.assertIsInstance(out, bytes)
            self.assertEqual(headers["Content-Type"], "image/png")
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(headers["Content-Security-Policy"], self.main.CSP)
            self.assertIn("default-src 'none'", headers["Content-Security-Policy"])
            for k, v in self.main.SECURITY_HEADERS.items():
                if k != "Cache-Control":
                    self.assertEqual(headers[k], v, k)
            self.assertEqual(headers["Cache-Control"], "private, max-age=31536000, immutable")
        out, code, _ = self.tile(x="-1", z="2", v="9")
        self.assertEqual((code, out), (200, TILE_2))
        self.assertEqual(self.tile(l="1", v="8")[1], 200)
        self.assertEqual(self.tile(d="nether", v="4")[1], 200)

    def test_kept_only_when_asked_for_by_its_current_version(self):
        for v, want in (("7", "private, max-age=31536000, immutable"), ("6", "private, no-store"), ("8", "private, no-store"),
                        (None, "private, no-store"), ("", "private, no-store"), ("x", "private, no-store"),
                        ("07", "private, no-store"), ("7.0", "private, no-store"), ("99999999999", "private, no-store")):
            for role in ROLES:
                out, code, headers = self.tile(role, v=v)
                self.assertEqual((code, out), (200, TILE), v)
                # "07" is the number 7: the same picture, and it may be kept.
                self.assertEqual(headers["Cache-Control"], "private, max-age=31536000, immutable" if v == "07" else want, v)
                self.assertNotIn("public", headers["Cache-Control"])
                self.assertTrue(headers["Cache-Control"].startswith("private"))

    def test_no_answer_of_the_route_is_ever_public(self):
        self.bucket["maptiles/world/over/0/5_5.png"] = b"<html>"
        answers = [self.tile(), self.tile(v="1"), self.tile(v=None), self.tile(x="9"), self.tile(d="x"), self.tile(key=None),
                   self.tile(x="5", z="5", v="1"), self.request("POST", "/api/map/tile")]
        self.assertEqual([a[1] for a in answers], [200, 200, 200, 404, 400, 404, 404, 404])
        for out, code, headers in answers:
            self.assertNotIn("public", headers["Cache-Control"])
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            if code != 200:
                self.assertEqual((headers["Cache-Control"], headers["Content-Type"]), ("private, no-store", "application/json"))

    def test_a_tile_not_in_the_index_is_never_fetched(self):
        self.bucket.update({"maptiles/world/over/0/9_9.png": TILE, "maptiles/world/end/0/0_0.png": TILE,
                            "maptiles/world/over/2/0_0.png": TILE, "maptiles/world/over/0/0_1.png": TILE})
        for over in ({"x": "9", "z": "9"}, {"d": "end"}, {"l": "2"}, {"l": "3"}, {"z": "1"},
                     {"x": "1", "z": "-2"}, {"d": "nether", "x": "-1", "z": "2"}):
            for role in ROLES:
                out, code, headers = self.tile(role, **over)
                self.assertEqual((code, json.loads(out)), (404, NOT_FOUND), over)
                self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(self.tile_reads(), [])
        self.assertEqual(self.reads, ["maptiles/world/map.json", "maptiles/world/markers.json", "maptiles/world/live/map.json"])
        self.assertEqual(len(self.main._map_fetches), 0)   # and it doesn't use up the fetch allowance

    def test_only_objects_under_the_worlds_map_folder_are_ever_read(self):
        self.bucket.update({"exports/secret.zip": b"zip", "logs/latest.log": b"log", "maptiles/second/over/0/0_0.png": TILE})
        tries = [{}, {"x": "-1", "z": "2"}, {"d": "../../exports"}, {"x": "../secret"}, {"l": "0/../.."},
                 {"d": "over", "l": "0", "x": "0", "z": "0/../../../../exports/secret.zip"}, {"world": "second"},
                 {"x": "5", "z": "5", "w": "second"}, {"d": "over%2F..%2F..%2Fexports"}, {"x": "0_0.png?alt=media&x="}]
        for over in tries:
            self.tile("owner", **over)
        for name in self.reads:
            self.assertRegex(name, r"^maptiles/world/(live/)?(map\.json|markers\.json|(over|nether|end)/[0-3]/-?\d+_-?\d+\.png)\Z")
        self.assertEqual(sorted(self.tile_reads()),
                         ["maptiles/world/over/0/-1_2.png", "maptiles/world/over/0/0_0.png", "maptiles/world/over/0/5_5.png"])

    def test_bad_queries_are_400(self):
        for over in ({"d": "sky"}, {"d": None}, {"d": "../x"}, {"l": "4"}, {"l": "-1"}, {"l": None}, {"l": "x"},
                     {"x": "1.5"}, {"x": None}, {"z": None}, {"z": "1e9"}, {"x": "12345678"}, {"z": "../../x"}, {"x": ""},
                     {"x": "0x1"}, {"x": " 1"}, {"z": "1\n"}, {"d": "Over"}):
            for role in ROLES:
                out, code, headers = self.tile(role, **over)
                self.assertEqual((code, json.loads(out)), (400, {"error": "Bad request."}), over)
                self.assertEqual((headers["Content-Type"], headers["Cache-Control"]), ("application/json", "private, no-store"))
        self.assertEqual(self.reads, [])       # refused before anything is read
        self.assertEqual(self.api.calls, [])   # ... or asked of Compute Engine
        out, code, _ = self.request("GET", "/api/map/tile")   # no query at all
        self.assertEqual(code, 400)

    def test_stored_bytes_that_are_not_a_tile_are_never_served(self):
        html = b"<!DOCTYPE html><html><script>alert(1)</script></html>" + b" " * 100
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>' + b" " * 100
        for name, stored in (("html", html), ("svg", svg), ("empty", b""), ("truncated", TILE[:-12]), ("256px", png(256, 256)),
                             ("RGB", png(colour=2)), ("interlaced", png(interlace=1)), ("html+png", html + TILE),
                             ("too large", png(extra=chunk(b"tEXt", b"p\0" + b"x" * self.main.maps.MAX_TILE_BYTES))),
                             ("missing", None)):
            self.load()
            if stored is None:
                del self.bucket["maptiles/world/over/0/0_0.png"]
            else:
                self.bucket["maptiles/world/over/0/0_0.png"] = stored
            for role in ROLES:
                out, code, headers = self.tile(role)
                self.assertEqual((code, json.loads(out)), (404, NOT_FOUND), name)
                self.assertEqual(headers["Content-Type"], "application/json", name)
                self.assertEqual(headers["Cache-Control"], "private, no-store", name)
            self.assertEqual((len(self.main._map_tiles), self.main._map_tile_bytes[0]), (0, 0), name)   # and never kept
            # Once the VM uploads a real one it is served.
            self.bucket["maptiles/world/over/0/0_0.png"] = TILE
            self.assertEqual(self.tile()[1], 200, name)

    def test_the_second_request_does_not_read_the_bucket(self):
        self.assertEqual(self.tile()[1], 200)
        self.assertEqual(self.tile_reads(), ["maptiles/world/over/0/0_0.png"])
        before = list(self.reads)
        self.bucket["maptiles/world/over/0/0_0.png"] = TILE_2   # same version in the index: the kept one is served
        for role in ROLES:
            for v in ("7", "1", None):
                out, code, headers = self.tile(role, v=v)
                self.assertEqual((code, out, headers["Content-Type"]), (200, TILE, "image/png"))
        self.assertEqual(self.reads, before)
        self.assertEqual(len(self.main._map_fetches), 1)
        self.assertEqual(self.main._map_tile_bytes[0], len(TILE))

    def test_a_redrawn_tile_gets_a_new_version_and_is_read_again(self):
        self.assertEqual(self.tile()[0], TILE)
        self.bucket["maptiles/world/over/0/0_0.png"] = TILE_2
        doc = index()
        doc["dims"]["over"]["tiles"]["0"]["0_0"] = 8
        self.bucket["maptiles/world/map.json"] = json.dumps(doc).encode()
        self.main._map_docs.clear()   # the index is re-read after MAP_CACHE_SECONDS
        out, code, headers = self.tile(v="7")     # the old address: the new picture, not to be kept
        self.assertEqual((code, out, headers["Cache-Control"]), (200, TILE_2, "private, no-store"))
        out, code, headers = self.tile(v="8")
        self.assertEqual((out, headers["Cache-Control"]), (TILE_2, "private, max-age=31536000, immutable"))
        self.assertEqual(self.tile_reads(), ["maptiles/world/over/0/0_0.png"] * 2)

    def test_the_tile_cache_is_bounded(self):
        self.main.MAP_TILE_CACHE_BYTES = len(TILE) + len(TILE_2)
        for x, z, v in (("0", "0", "7"), ("-1", "2", "9"), ("5", "5", "1")):
            self.assertEqual(self.tile(x=x, z=z, v=v)[1], 200)
            self.assertLessEqual(self.main._map_tile_bytes[0], self.main.MAP_TILE_CACHE_BYTES)
            self.assertEqual(self.main._map_tile_bytes[0], sum(len(d) for d in self.main._map_tiles.values()))
        self.assertEqual([k[3:5] for k in self.main._map_tiles], [(-1, 2), (5, 5)])   # the oldest went
        self.assertEqual(self.tile()[1], 200)                                         # and is simply read again
        self.assertEqual(self.tile_reads().count("maptiles/world/over/0/0_0.png"), 2)

    def test_the_fetch_cap_is_a_429_with_retry_after(self):
        self.main.MAP_FETCHES_PER_MINUTE = 2
        self.assertEqual(self.tile()[1], 200)
        self.assertEqual(self.tile(x="-1", z="2", v="9")[1], 200)
        for role in ROLES:   # all viewers together, staff too
            out, code, headers = self.tile(role, x="5", z="5", v="1")
            self.assertEqual(code, 429, role)
            self.assertEqual(headers["Retry-After"], "10")
            self.assertEqual((headers["Content-Type"], headers["Cache-Control"]), ("application/json", "private, no-store"))
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
            self.assertEqual(set(json.loads(out)), {"error"})
        self.assertEqual(len(self.tile_reads()), 2)
        # Tiles already here are still served, and so are the map and the status.
        self.assertEqual(self.tile()[1], 200)
        self.assertEqual(self.get("/api/map")[0], 200)
        self.assertEqual(self.get("/api/status")[0], 200)
        # A minute on, the bucket may be read again.
        self.main._map_fetches.extend([t - 61 for t in list(self.main._map_fetches)])
        for _ in range(2):
            self.main._map_fetches.popleft()
        out, code, _ = self.tile(x="5", z="5", v="1")
        self.assertEqual((code, out), (200, TILE))
        self.assertEqual(len(self.tile_reads()), 3)

    def test_the_default_cap(self):
        self.assertEqual(self.main.MAP_FETCHES_PER_MINUTE, 240)
        now = time.time()
        self.main._map_fetches.extend([now] * 240)
        self.assertEqual(self.tile()[1], 429)
        self.assertEqual(self.tile_reads(), [])

    def test_a_world_switch_serves_the_new_worlds_map_only(self):
        self.bucket.update({
            "maptiles/second/map.json": json.dumps(index({"over": {"at": 9, "tiles": {"0": {"0_0": 7, "4_4": 2}}}})).encode(),
            "maptiles/second/markers.json": json.dumps({"v": 1, "spawn": {"x": 1, "y": 2, "z": 3},
                                                    "over": {"portals": [[7, 7, 7]], "beds": [[9, 9, 9]]}}).encode(),
            "maptiles/second/over/0/0_0.png": TILE_2, "maptiles/second/over/0/4_4.png": TILE_2})
        self.assertEqual(self.tile()[0], TILE)             # the first world's tile, now kept in memory
        self.assertEqual(self.get("/api/map")[1]["world"], "world")
        code, st = self.post("/api/world/switch", "owner", {"name": "second"})
        self.assertEqual((code, st["world"]), (200, "second"))
        del self.reads[:]
        for role in ROLES:
            code, out = self.get("/api/map", role)
            self.assertEqual((out["world"], out["world_title"]), ("second", "Second"))
            self.assertEqual(out["map"]["dims"], {"over": {"at": 9, "tiles": {"0": {"0_0": 7, "4_4": 2}, "1": {}, "2": {}, "3": {}}}})
            self.assertEqual(out["map"]["markers"]["over"]["portals"], [[7, 7, 7]])
            self.assertNotIn("[100, 70, -200]", json.dumps(out))   # the first world's portal
            # Same address, same version number as the first world's tile: the new world's picture.
            out, code, _ = self.tile(role)
            self.assertEqual((code, out), (200, TILE_2), role)
            self.assertEqual(self.tile(role, x="4", z="4", v="2")[0], TILE_2)
            # Tiles only the first world has are gone, whatever is asked for.
            for over in ({"x": "-1", "z": "2", "v": "9"}, {"x": "5", "z": "5"}, {"d": "nether", "v": "4"}, {"l": "1", "v": "8"},
                         {"world": "world"}):
                got = self.tile(role, **over)
                self.assertNotEqual(got[0], TILE, over)
            self.assertEqual(self.tile(role, x="-1", z="2", v="9")[1], 404)
        self.assertTrue(self.reads)
        for name in self.reads:
            self.assertTrue(name.startswith("maptiles/second/"), name)
        self.assertEqual(sorted(set(self.tile_reads())), ["maptiles/second/over/0/0_0.png", "maptiles/second/over/0/4_4.png"])

    def test_a_world_without_a_map_shows_none_after_a_switch(self):
        self.assertEqual(self.tile()[1], 200)
        self.post("/api/world/switch", "owner", {"name": "second"})
        for role in ROLES:
            code, out = self.get("/api/map", role)
            self.assertEqual((out["world"], out["map"], out["why"]), ("second", None, "none"))
            self.assertEqual(self.tile(role)[1], 404)
        self.assertEqual(self.tile_reads(), ["maptiles/world/over/0/0_0.png"])


# --------------------------------------------------------------------------
# Status
# --------------------------------------------------------------------------

class Heights(PageBase):
    """main.map_height: the y of the top block, from the heights file beside a level-0 tile.
    (The routes that use it, add a pin and GET /api/map/height, are in tests/test_waypoints.py.)"""

    def setUp(self):
        super().setUp()
        self.bucket.update({"maptiles/world/over/h/0_0.png": HEIGHTS, "maptiles/world/over/h/-1_2.png": HEIGHTS_2})

    def y(self, dim, x, z, world="world"):
        return self.main.map_height(world, dim, x, z)

    def heights_read(self):
        return [n for n in self.reads if "/h/" in n]

    def test_the_height_of_a_block(self):
        self.assertEqual(self.y("overworld", 10, 20), 74)
        self.assertEqual(self.reads, ["maptiles/world/map.json", "maptiles/world/markers.json", "maptiles/world/live/map.json", "maptiles/world/over/h/0_0.png"])
        self.assertEqual([self.y("overworld", x, z) for x, z in ((10, 21), (11, 20), (0, 0), (511, 511), (300, 7))],
                         [75, -3, -64, 319, 0])
        self.assertEqual(self.y("overworld", -1, 1029), 201)        # tile -1,2: the block's place inside it is x & 511, z & 511
        self.assertEqual(self.y("overworld", -512, 1024), None)
        self.assertEqual(self.heights_read(), ["maptiles/world/over/h/0_0.png", "maptiles/world/over/h/-1_2.png"])

    def test_none_where_nothing_is_drawn(self):
        for x, z in ((9, 20), (1, 1), (256, 256), (-2, 1029)):
            self.assertIsNone(self.y("overworld", x, z), (x, z))

    def test_a_heights_file_is_read_once_and_then_kept(self):
        for _ in range(5):
            self.assertEqual(self.y("overworld", 10, 20), 74)
            self.assertEqual(self.y("overworld", 11, 20), -3)
        self.assertEqual(self.heights_read(), ["maptiles/world/over/h/0_0.png"])
        self.assertEqual(self.main._map_tiles[("world", "over", "h", 0, 0, 7)], HEIGHTS)     # under the tile's version
        self.assertEqual(self.main._map_tile_bytes[0], len(HEIGHTS))                         # and counted in the tile cache
        self.assertNotIn(("world", "over", 0, 0, 0, 7), self.main._map_tiles)                # not under the picture's key

    def test_heights_and_pictures_never_stand_in_for_each_other(self):
        self.assertEqual(self.tile()[0], TILE)
        self.assertEqual(self.y("overworld", 10, 20), 74)
        self.assertEqual(self.tile()[0], TILE)
        self.assertEqual(self.tile_reads(), ["maptiles/world/over/0/0_0.png", "maptiles/world/over/h/0_0.png"])
        # No request can ask the tile route for a heights file: its level is one of 0 to 3.
        for over in ({"l": "h"}, {"l": "H"}, {"d": "over/h"}, {"l": "h/0"}, {"l": ""}):
            out, code, _ = self.tile(**over)
            self.assertEqual((code, json.loads(out)), (400, {"error": "Bad request."}), over)
        self.assertEqual(self.heights_read(), ["maptiles/world/over/h/0_0.png"])

    def test_a_new_version_of_the_tile_is_a_new_read(self):
        self.assertEqual(self.y("overworld", 10, 20), 74)
        self.bucket["maptiles/world/map.json"] = json.dumps(index(dims={"over": {"at": 5, "tiles": {"0": {"0_0": 8}}}})).encode()
        self.bucket["maptiles/world/over/h/0_0.png"] = heights_png({(10, 20): 90})
        self.main._map_docs.clear()
        self.assertEqual(self.y("overworld", 10, 20), 90)
        self.assertEqual(len(self.heights_read()), 2)

    def test_only_where_the_cleaned_index_has_a_level_0_tile(self):
        # The files are there, but the index doesn't name a level-0 tile for them: never fetched.
        self.bucket.update({f"maptiles/world/{d}/h/{k}.png": HEIGHTS for d, k in
                            (("over", "1_0"), ("over", "9_9"), ("end", "0_0"), ("over", "0_-1"), ("nether", "0_0"))})
        for dim, x, z in (("overworld", 512 + 10, 20), ("overworld", 9 * 512 + 10, 9 * 512 + 20), ("the_end", 10, 20),
                          ("overworld", 10, -492), ("overworld", 29_999_999, -29_999_999), ("overworld", -30_000_000, 30_000_000)):
            self.assertIsNone(self.y(dim, x, z), (dim, x, z))
        self.assertEqual(self.heights_read(), [])
        # Level 1 has 0_0 only; level 0 decides. And an index that isn't one is no index.
        self.bucket["maptiles/world/map.json"] = json.dumps(index(dims={"over": {"at": 5, "tiles": {"1": {"0_0": 8}}}})).encode()
        self.main._map_docs.clear()
        self.assertIsNone(self.y("overworld", 10, 20))
        for junk in (b"<html>", b"{}", json.dumps(index(v=2)).encode(),
                     json.dumps(index(dims={"over": {"at": 5, "tiles": {"0": {"../../x": 1, "0_0": "7", "0_0 ": 7}}}})).encode()):
            self.bucket["maptiles/world/map.json"] = junk
            self.main._map_docs.clear()
            self.assertIsNone(self.y("overworld", 10, 20), junk[:20])
        del self.bucket["maptiles/world/map.json"]
        self.main._map_docs.clear()
        self.assertIsNone(self.y("overworld", 10, 20))
        self.assertEqual(self.heights_read(), [])
        self.assertTrue(all(n.endswith(("/map.json", "/markers.json")) for n in self.reads), self.reads)

    def test_the_end_has_heights_once_it_is_drawn(self):
        self.bucket["maptiles/world/map.json"] = json.dumps(index(dims={"end": {"at": 5, "tiles": {"0": {"0_0": 3}}}})).encode()
        self.bucket["maptiles/world/end/h/0_0.png"] = heights_png({(0, 0): 60})
        self.assertEqual(self.y("the_end", 0, 0), 60)
        self.assertIsNone(self.y("overworld", 0, 0))                # not in this index any more
        self.assertEqual(self.heights_read(), ["maptiles/world/end/h/0_0.png"])

    def test_never_for_the_nether_or_a_dimension_that_is_not_the_games_name(self):
        self.bucket["maptiles/world/nether/h/0_0.png"] = HEIGHTS    # the index has nether 0_0; there is still no "surface"
        for dim in ("the_nether", "nether", "over", "end", "minecraft:overworld", "Overworld", "overworld ", "", None, 0, "h"):
            self.assertIsNone(self.y(dim, 10, 20), dim)
        self.assertEqual(self.reads, [])                            # not even the index is asked for

    def test_none_while_the_map_is_off(self):
        for env in ({"EXPORT_BUCKET": ""}, {"PAGE_SA": ""}):
            self.load(**env)
            self.bucket["maptiles/world/over/h/0_0.png"] = HEIGHTS
            self.assertIsNone(self.y("overworld", 10, 20), env)
            self.assertEqual(self.reads, [])

    def test_each_world_has_its_own(self):
        self.assertIsNone(self.y("overworld", 10, 20, world="second"))          # no map of that world yet
        self.assertEqual(self.heights_read(), [])
        self.bucket.update({"maptiles/second/map.json": json.dumps(index(dims={"over": {"at": 5, "tiles": {"0": {"0_0": 7}}}})).encode(),
                            "maptiles/second/over/h/0_0.png": heights_png({(10, 20): -40})})
        self.main._map_docs.clear()
        self.assertEqual((self.y("overworld", 10, 20, world="second"), self.y("overworld", 10, 20)), (-40, 74))
        self.assertEqual(self.heights_read(), ["maptiles/second/over/h/0_0.png", "maptiles/world/over/h/0_0.png"])

    def test_what_the_bucket_holds_is_not_trusted(self):
        html = b"<!DOCTYPE html><html><body><script>alert(document.cookie)</script></body></html>"
        for name, data in {"missing": None, "html": html, "html, padded": html + b" " * 400, "256 wide": png(width=256),
                           "truncated": HEIGHTS[:-12], "trailing junk": HEIGHTS + b"<script>", "json": b'{"y": 74}',
                           "too large": png(extra=chunk(b"tEXt", b"p\0" + b"x" * maps.MAX_TILE_BYTES))}.items():
            self.bucket["maptiles/world/over/h/0_0.png"] = data
            if data is None:
                del self.bucket["maptiles/world/over/h/0_0.png"]
            self.main._map_no_height.clear()
            self.assertIsNone(self.y("overworld", 10, 20), name)
            self.assertEqual(len(self.main._map_tiles), 0, name)                 # and nothing of it is kept
        # A tile by its header, but not heights as the renderer writes them: nothing, whatever it holds.
        for name, data in {"a picture tile": TILE_2, "rows not filtered": heights_png({(10, 20): 74}, rest=0),
                           "two chunks": heights_png({(10, 20): 74}, parts=2),
                           "a bomb": HEIGHTS[:33] + chunk(b"IDAT", zlib.compress(bytes(60_000_000), 9)) + HEIGHTS[-12:]}.items():
            self.bucket["maptiles/world/over/h/0_0.png"] = data
            self.main._map_tiles.clear()
            self.main._map_tile_bytes[0] = 0
            self.assertIsNone(self.y("overworld", 10, 20), name)
            self.assertIsNone(self.y("overworld", 0, 0), name)
        # A heights tile that isn't there, or isn't one, is not asked for again for a moment.
        self.bucket["maptiles/world/over/h/0_0.png"] = "not bytes"
        self.main._map_no_height.clear()
        self.assertIsNone(self.y("overworld", 10, 20))
        self.bucket["maptiles/world/over/h/0_0.png"] = HEIGHTS
        self.assertIsNone(self.y("overworld", 10, 20))
        self.main._map_no_height.clear()
        self.main._map_tiles.clear()
        self.assertEqual(self.y("overworld", 10, 20), 74)

    def test_the_answer_is_a_whole_number_or_none_whatever_the_file_says(self):
        # Red and green can say anything from -2048 to 63487. The caller holds it to a y the game can have
        # (waypoints.Page._height); here it is only ever an int.
        self.bucket["maptiles/world/over/h/0_0.png"] = heights_png({(0, 0): (255, 255, 0, 255), (1, 0): (0, 0, 0, 255),
                                                                    (2, 0): (255, 255, 255, 254)})
        got = [self.y("overworld", x, 0) for x in range(3)]
        self.assertEqual(got, [63487, -2048, None])
        self.assertTrue(all(g is None or type(g) is int for g in got))

    def test_a_bucket_that_cannot_be_read_is_an_error_not_a_height(self):
        def broken(name, limit):
            self.reads.append(name)
            raise self.main.ComputeError("GET map object: HTTP 503")
        fine = self.main._gcs_bytes
        self.assertEqual(self.y("overworld", -1, 1029), 201)        # the index, and one heights file, are already kept
        self.main._gcs_bytes = broken
        with self.assertRaises(self.main.ComputeError):
            self.y("overworld", 10, 20)
        self.assertEqual(self.y("overworld", -1, 1029), 201)        # what is kept still answers
        self.assertIsNone(self.y("the_nether", 10, 20))
        self.main._gcs_bytes = fine
        self.assertEqual(self.y("overworld", 10, 20), 74)           # the failure was not remembered

    def test_the_cache_is_bounded_together_with_the_tiles(self):
        self.main.MAP_TILE_CACHE_BYTES = len(HEIGHTS) + len(HEIGHTS_2) + 10
        self.assertEqual(self.y("overworld", 10, 20), 74)
        self.assertEqual(self.y("overworld", -1, 1029), 201)
        self.assertEqual(self.tile()[1], 200)                       # a picture pushes the oldest (the first heights) out
        self.assertNotIn(("world", "over", "h", 0, 0, 7), self.main._map_tiles)
        self.assertLessEqual(self.main._map_tile_bytes[0], self.main.MAP_TILE_CACHE_BYTES)
        self.assertEqual(self.main._map_tile_bytes[0], sum(len(v) for v in self.main._map_tiles.values()))
        self.assertEqual(self.y("overworld", 10, 20), 74)           # read again, that is all
        self.assertEqual(self.main._map_tile_bytes[0], sum(len(v) for v in self.main._map_tiles.values()))


class CleanState(unittest.TestCase):
    def setUp(self):
        self.main = load_main()

    def clean(self, **over):
        return self.main.clean_state({"at": 100, "rev": 1, "world": "world", "phase": "idle", "worlds": [], **over})

    def test_down_is_true_or_false(self):
        self.assertIs(self.clean()["down"], False)
        self.assertIs(self.clean(down=True)["down"], True)
        for v in (False, None, 1, "true", "yes", [True], {"v": True}, 1.0, "<b>"):
            self.assertIs(self.clean(down=v)["down"], False, v)

    def test_map_is_a_fixed_code_and_a_time(self):
        self.assertIsNone(self.clean()["map"])
        self.assertEqual(self.main.MAP_STATES, ("drawing", "uploading", "done", "kept", "failed", "stopped"))
        for state in self.main.MAP_STATES:
            self.assertEqual(self.clean(map={"state": state, "at": 55})["map"], {"state": state, "at": 55})
        self.assertEqual(self.clean(map={"state": "done", "at": 55, "seed": 1, "error": "<script>", "world": "x",
                                         "tiles": 900, "path": "/srv"})["map"], {"state": "done", "at": 55})
        for at in (None, "55", -1, 1.5, True, [55], 2**60):
            self.assertEqual(self.clean(map={"state": "drawing", "at": at})["map"], {"state": "drawing", "at": 0}, at)
        for bad in (None, "drawing", ["drawing"], 5, True, {}, {"at": 5}, {"state": "Drawing"}, {"state": "drawing "},
                    {"state": "<img src=x>"}, {"state": None}, {"state": ["done"]}, {"state": "rm -rf"}, {"state": 1}):
            self.assertIsNone(self.clean(map=bad)["map"], bad)

    def test_mapv_is_a_whole_number_or_nothing(self):
        self.assertEqual(self.clean()["mapv"], 0)
        for v in (1, 55, 1_800_000_000, 2**40):
            self.assertEqual(self.clean(mapv=v)["mapv"], v)
        for v in (0, -1, 2**40 + 1, 2**60, "1800000000", 1.5, 1800000000.0, True, None, [5], {"v": 5}, "<b>", "soon"):
            self.assertEqual(self.clean(mapv=v)["mapv"], 0, v)
        self.assertIs(type(self.clean(mapv=7)["mapv"]), int)

    def test_nothing_else_about_them_gets_through(self):
        got = self.clean(down=True, map={"state": "done", "at": 1}, seed="123", map_seed="123")
        self.assertNotIn("seed", json.dumps(got))
        self.assertEqual(set(got["map"]), {"state", "at"})


class CleanPositions(unittest.TestCase):
    def setUp(self):
        self.main = load_main()
        self.clean = self.main.clean_positions

    def doc(self, *players, **over):
        return {"v": 1, "at": 1700000000, "players": list(players), **over}

    def test_good_positions_pass(self):
        got = self.clean(self.doc({"name": "Friend_1", "dim": "over", "x": 10, "y": 64, "z": -20},
                                  {"name": "Alex", "dim": "nether", "x": -3, "y": 100, "z": 4},
                                  {"name": "abc", "dim": "end", "x": 0, "y": 0, "z": 0}))
        self.assertEqual(got, {"at": 1700000000, "players": [
            {"name": "Friend_1", "dim": "over", "x": 10, "y": 64, "z": -20},
            {"name": "Alex", "dim": "nether", "x": -3, "y": 100, "z": 4},
            {"name": "abc", "dim": "end", "x": 0, "y": 0, "z": 0}]})

    def test_nothing_is_none(self):
        for bad in (None, "", [], 5, {}, {"v": 1}, {"v": 2, "at": 5, "players": []}, {"v": 1, "at": 0}, {"v": 1, "at": "5"},
                    {"v": 1, "at": -5}, {"v": 1, "at": 1.5}, {"v": 1, "at": True}, {"v": 1, "at": 2**41}):
            self.assertIsNone(self.clean(bad), bad)
        for players in (None, "Alex", {"name": "Alex"}, 5):
            self.assertEqual(self.clean({"v": 1, "at": 5, "players": players}), {"at": 5, "players": []})

    def test_hostile_names_are_dropped(self):
        ok = {"dim": "over", "x": 1, "y": 2, "z": 3}
        names = ["<img src=x>", "<script>", "a" * 17, "ab", "", "Al ex", "Alex\n", "Alex\x00", "Álex", "Alex;drop", "../Alex",
                 "Alex'", 'Al"ex', None, 5, True, ["Alex"], {"n": "Alex"}, "x" * 5000, "Alex<", "&lt;Alex", "Al-ex", "Al.ex"]
        got = self.clean(self.doc(*[dict(ok, name=n) for n in names], dict(ok, name="Alex")))
        self.assertEqual(got["players"], [dict(ok, name="Alex")])
        self.assertNotIn("<", json.dumps(got))

    def test_the_same_name_twice_is_kept_once_whatever_the_case(self):
        got = self.clean(self.doc({"name": "Alex", "dim": "over", "x": 1, "y": 2, "z": 3},
                                  {"name": "ALEX", "dim": "nether", "x": 9, "y": 9, "z": 9},
                                  {"name": "alex", "dim": "end", "x": 8, "y": 8, "z": 8},
                                  {"name": "Alex", "dim": "over", "x": 7, "y": 7, "z": 7}))
        self.assertEqual(got["players"], [{"name": "Alex", "dim": "over", "x": 1, "y": 2, "z": 3}])
        # A dropped entry doesn't take the name: the first usable one counts.
        got = self.clean(self.doc({"name": "Alex", "dim": "sky", "x": 1, "y": 2, "z": 3},
                                  {"name": "alex", "dim": "over", "x": 4, "y": 5, "z": 6}))
        self.assertEqual(got["players"], [{"name": "alex", "dim": "over", "x": 4, "y": 5, "z": 6}])

    def test_unknown_dimensions_are_dropped(self):
        for dim in (None, "", "overworld", "Over", "OVER", "minecraft:overworld", "the_end", "sky", "over ", 0, True,
                    ["over"], "<b>", "twilightforest:twilight_forest"):
            got = self.clean(self.doc({"name": "Alex", "dim": dim, "x": 1, "y": 2, "z": 3}))
            self.assertEqual(got["players"], [], dim)
        self.assertEqual(self.main.POS_DIMS, maps.DIMS)

    def test_only_whole_numbers_inside_the_world(self):
        lim = self.main.WORLD_LIMIT
        self.assertEqual(lim, 30_000_000)
        for k, bad in [(k, v) for k in "xyz" for v in (None, "1", 1.5, 1.0, True, False, [1], {"v": 1}, "NaN", float("inf"),
                                                           10**30, -10**30)] + [
                ("x", lim + 1), ("x", -lim - 1), ("z", lim + 1), ("z", -lim - 1), ("y", 4097), ("y", -4097)]:
            p = {"name": "Alex", "dim": "over", "x": 1, "y": 2, "z": 3}
            p[k] = bad
            self.assertEqual(self.clean(self.doc(p))["players"], [], (k, bad))
        for k in "xyz":
            p = {"name": "Alex", "dim": "over", "x": 1, "y": 2, "z": 3}
            del p[k]
            self.assertEqual(self.clean(self.doc(p))["players"], [], k)
        edge = {"name": "Alex", "dim": "over", "x": lim, "y": -4096, "z": -lim}
        self.assertEqual(self.clean(self.doc(edge))["players"], [edge])

    def test_extra_keys_are_dropped(self):
        got = self.clean(self.doc({"name": "Alex", "dim": "over", "x": 1, "y": 2, "z": 3, "seed": 5, "uuid": "u", "ip": "198.51.100.7",
                                   "health": 20, "yaw": 1.5, "bed": [1, 2, 3], "html": "<b>"}, seed=5, world="x", note="<b>"))
        self.assertEqual(got, {"at": 1700000000, "players": [{"name": "Alex", "dim": "over", "x": 1, "y": 2, "z": 3}]})

    def test_the_list_is_capped(self):
        got = self.clean(self.doc(*[{"name": f"P_{i}", "dim": "over", "x": i, "y": 64, "z": i} for i in range(500)]))
        self.assertEqual(len(got["players"]), self.main.MAX_POSITIONS)
        self.assertEqual(self.main.MAX_POSITIONS, 40)
        # Junk at the front can't be used to read further either.
        got = self.clean(self.doc(*(["junk"] * 40), {"name": "Alex", "dim": "over", "x": 1, "y": 2, "z": 3}))
        self.assertEqual(got["players"], [])

    def test_entries_that_are_not_objects_are_dropped(self):
        got = self.clean(self.doc(None, "Alex", 5, ["Alex", "over", 1, 2, 3], True,
                                  {"name": "Alex", "dim": "over", "x": 1, "y": 2, "z": 3}))
        self.assertEqual([p["name"] for p in got["players"]], ["Alex"])


def stats(now, online=("Friend_1", "Steve_2", "Stranger")):
    return {"v": 1, "at": int(now), "day": "2026-12-24", "online": list(online), "players": [],
            "month_seconds": 0, "spark": [0] * 14}


def state(now, **over):
    return {"at": int(now), "rev": 3, "world": "world", "phase": "idle", "worlds": [], **over}


POS = [{"name": "Friend_1", "dim": "over", "x": 10, "y": 64, "z": -20},
       {"name": "Steve_2", "dim": "nether", "x": 1, "y": 30, "z": 2},
       {"name": "Stranger", "dim": "over", "x": 5, "y": 5, "z": 5},      # online, but not on the allowlist
       {"name": "OwnerName", "dim": "end", "x": 7, "y": 7, "z": 7}]      # on the allowlist, but not shown as online


class StatusPositions(PageBase):
    def running(self, pos_at=None, players=POS, **env):
        self.load(status="RUNNING", **env)
        now = time.time()
        self.ping = {"online": 2, "max": 10, "version": "1.20.1"}
        self.api.guest = state(now)
        self.api.stats = stats(now)
        self.api.pos = {"v": 1, "at": int(now if pos_at is None else pos_at), "players": list(players)}

    def positions(self, role):
        st = self.get("/api/status", role)[1]
        return st.get("positions", "absent"), st

    def test_staff_get_positions_and_friends_do_not(self):
        self.running()
        for role in ("moderator", "owner"):
            got, st = self.positions(role)
            self.assertEqual(got, POS[:2], role)
            self.assertEqual(st["online_players"], ["Friend_1", "Steve_2"])
            self.assertIn("map.positions", st["can"])
        got, st = self.positions("friend")
        self.assertEqual(got, "absent")
        self.assertNotIn("map.positions", st["can"])
        self.assertEqual(st["online_players"], ["Friend_1", "Steve_2"])   # names: yes (the default); where: no
        for p in POS:
            self.assertNotIn(json.dumps({k: p[k] for k in "xyz"})[1:-1], json.dumps(st))

    def test_friends_get_positions_only_with_the_setting(self):
        self.running(SHOW_POSITIONS_TO_FRIENDS="true")
        self.assertTrue(self.main.positions_shown({"v": 1}))
        for role in ROLES:
            got, st = self.positions(role)
            self.assertEqual(got, POS[:2], role)
            self.assertIn("map.positions", st["can"])
        for value in ("false", "", "1", "yes"):
            self.running(SHOW_POSITIONS_TO_FRIENDS=value)
            self.assertFalse(self.main.positions_shown({"v": 1}), value)
            self.assertEqual(self.positions("friend")[0], "absent", value)

    def test_never_when_names_are_hidden_from_friends(self):
        self.running(SHOW_POSITIONS_TO_FRIENDS="true", SHOW_ONLINE_NAMES_TO_FRIENDS="false")
        self.assertFalse(self.main.positions_shown({"v": 1}))
        self.assertFalse(self.main.positions_shown({"v": 1, "positions_to_friends": True}))
        got, st = self.positions("friend")
        self.assertEqual((got, st["online_players"]), ("absent", []))
        for name in ("Friend_1", "Steve_2"):
            self.assertNotIn(name, json.dumps(st))
        for role in ("moderator", "owner"):
            self.assertEqual(self.positions(role)[0], POS[:2], role)

    def test_only_names_shown_as_online(self):
        # The allowlist and the online list decide, whatever mc/pos says.
        self.running(SHOW_POSITIONS_TO_FRIENDS="true")
        for role in ROLES:
            got, st = self.positions(role)
            self.assertEqual([p["name"] for p in got], st["online_players"], role)
            self.assertNotIn("Stranger", json.dumps(st))
            self.assertNotIn("OwnerName", [p["name"] for p in got])
        # Name case follows the allowlist check (case-insensitive), and only one entry per name.
        self.running(players=[dict(POS[0], name="FRIEND_1"), dict(POS[0], name="friend_1", x=99)])
        self.assertEqual(self.positions("owner")[0], [dict(POS[0], name="FRIEND_1")])
        # Nobody shown as online (the server doesn't answer, or says nobody is on): no positions.
        self.running()
        self.ping = None
        self.assertEqual(self.positions("owner")[0], [])
        self.running()
        self.ping = {"online": 0, "max": 10, "version": "1.20.1"}
        self.assertEqual(self.positions("owner")[0], [])
        self.running()
        self.api.stats = stats(time.time(), online=())
        self.assertEqual(self.positions("owner")[0], [])

    def test_never_when_the_report_is_stale(self):
        now = time.time()
        for age, shown in ((0, True), (60, True), (85, True), (91, False), (300, False), (86400, False)):
            self.running(pos_at=now - age)
            self.assertEqual(self.positions("owner")[0], POS[:2] if shown else [], age)
        # The summary the names come from must be current too.
        self.running()
        self.api.stats = stats(now - self.main.STATE_FRESH - 5)
        got, st = self.positions("owner")
        self.assertEqual((got, st["online_players"]), ([], []))

    def test_never_from_before_this_boot(self):
        now = time.time()
        self.running(pos_at=now - 30)
        self.api.inst["lastStartTimestamp"] = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 10))
        self.api.stats = stats(now)     # the names are from this boot; the positions are not
        self.api.guest = state(now)
        got, st = self.positions("owner")
        self.assertEqual((got, st["online_players"]), ([], ["Friend_1", "Steve_2"]))
        self.api.inst["lastStartTimestamp"] = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 60))
        self.main._guest_cache[0] = 0
        self.assertEqual(self.positions("owner")[0], POS[:2])

    def test_never_when_the_vm_is_off(self):
        self.running()
        self.assertEqual(self.positions("owner")[0], POS[:2])
        for status in ("TERMINATED", "STOPPING"):
            self.api.inst["status"] = status
            self.assertEqual(self.positions("owner")[0], [], status)

    def test_no_report_or_a_hostile_one_is_an_empty_list(self):
        for pos in (None, "", "not json", "[]", {"v": 2, "at": int(time.time()), "players": POS},
                    {"v": 1, "at": int(time.time()), "players": [{"name": "<img src=x>", "dim": "over", "x": 1, "y": 2, "z": 3},
                                                                 dict(POS[0], x=10**9), dict(POS[1], dim="sky")]},
                    "x" * 100000):
            self.running()
            self.api.pos = pos
            for role in ("moderator", "owner"):
                got, st = self.positions(role)
                self.assertEqual(got, [])
                self.assertNotIn("<", json.dumps(st))

    def test_positions_carry_nothing_but_a_name_a_dimension_and_three_numbers(self):
        self.running(players=[dict(p, seed=1, uuid="u", ip="198.51.100.7", bed=[1, 2, 3]) for p in POS])
        for p in self.positions("owner")[0]:
            self.assertEqual(set(p), {"name", "dim", "x", "y", "z"})


class StatusMap(PageBase):
    def test_map_on_follows_the_setup_and_is_the_same_for_everyone(self):
        for role in ROLES:
            self.assertEqual(self.get("/api/status", role)[1]["map"], {"on": True, "job": None, "v": 0, "live": 0})
        for env in ({"EXPORT_BUCKET": ""}, {"PAGE_SA": ""}):
            self.load(**env)
            for role in ROLES:
                self.assertEqual(self.get("/api/status", role)[1]["map"], {"on": False, "job": None, "v": 0, "live": 0})
        self.assertEqual(self.reads, [])   # the status never reads the bucket

    def test_map_job_is_the_agents_fixed_code_while_the_report_is_fresh(self):
        now = time.time()
        for code in ("drawing", "uploading", "done", "kept", "failed", "stopped"):
            self.load(status="RUNNING")
            self.api.guest = state(now, down=True, map={"state": code, "at": int(now)})
            for role in ROLES:
                self.assertEqual(self.get("/api/status", role)[1]["map"], {"on": True, "job": code, "v": 0, "live": 0}, code)
        for guest in (state(now), state(now, map={"state": "<b>"}), state(now, map="drawing"),
                      state(now - self.main.STATE_FRESH - 5, map={"state": "drawing", "at": 1})):   # stale
            self.load(status="RUNNING")
            self.api.guest = guest
            self.assertEqual(self.get("/api/status")[1]["map"], {"on": True, "job": None, "v": 0, "live": 0})
        # From before this boot, or with the VM off: not a job that is running now.
        self.load(status="RUNNING")
        self.api.guest = state(now - 30, map={"state": "drawing", "at": 1})
        self.api.inst["lastStartTimestamp"] = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 5))
        self.assertIsNone(self.get("/api/status")[1]["map"]["job"])
        self.load(status="TERMINATED")
        self.api.guest = state(now, map={"state": "drawing", "at": 1})
        self.assertIsNone(self.get("/api/status")[1]["map"]["job"])

    def test_map_v_is_the_agents_version_while_the_report_is_fresh(self):
        now = time.time()
        self.load(status="RUNNING")
        self.api.guest = state(now, mapv=1_800_000_123)
        got = [self.get("/api/status", role)[1]["map"] for role in ROLES]
        self.assertEqual(got, [{"on": True, "job": None, "v": 1_800_000_123, "live": 0}] * 3)   # the same for everyone
        self.assertEqual(self.reads, [])                              # the status never reads the bucket
        self.load(status="RUNNING")                                   # with the full pass's state beside it
        self.api.guest = state(now, down=True, mapv=5, map={"state": "uploading", "at": int(now)})
        self.assertEqual(self.get("/api/status")[1]["map"], {"on": True, "job": "uploading", "v": 5, "live": 0})
        for bad in (0, -5, "5", 5.5, True, None, [5], "<b>", 2**60):
            self.load(status="RUNNING")
            self.api.guest = state(now, mapv=bad)
            self.assertEqual(self.get("/api/status")[1]["map"]["v"], 0, bad)
        self.load(status="RUNNING")                                   # a stale report
        self.api.guest = state(now - self.main.STATE_FRESH - 5, mapv=77)
        self.assertEqual(self.get("/api/status")[1]["map"]["v"], 0)
        self.assertEqual(self.main._map_live, [0])
        self.load(status="RUNNING")                                   # from before this boot
        self.api.guest = state(now - 30, mapv=77)
        self.api.inst["lastStartTimestamp"] = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 5))
        self.assertEqual(self.get("/api/status")[1]["map"]["v"], 0)
        for status in ("TERMINATED", "STOPPING", "PROVISIONING"):
            self.load(status=status)
            self.api.guest = state(now, mapv=77)
            self.assertEqual(self.get("/api/status")[1]["map"]["v"], 0, status)

    def test_map_live_is_the_setting_in_minutes(self):
        os.environ.pop("MAP_LIVE_MINUTES", None)
        self.load()
        self.assertEqual(self.main.MAP_LIVE_MINUTES, 0)               # not set: only when the server stops
        for raw, want in (("5", 5), ("2", 2), ("60", 60), ("0", 0), ("", 0), ("61", 60), ("1000", 60), ("-3", 0),
                          ("abc", 0), ("5.5", 0), ("5 minutes", 0), ("true", 0), (" 7 ", 7), ("1", 2)):
            self.load(MAP_LIVE_MINUTES=raw)
            self.assertEqual(self.main.MAP_LIVE_MINUTES, want, raw)
            got = {json.dumps(self.get("/api/status", role)[1]["map"], sort_keys=True) for role in ROLES}
            self.assertEqual(got, {json.dumps({"on": True, "job": None, "v": 0, "live": want}, sort_keys=True)}, raw)
        self.load(MAP_LIVE_MINUTES="5", EXPORT_BUCKET="")             # (the map itself not set up: "on" says so)
        self.assertEqual(self.get("/api/status")[1]["map"], {"on": False, "job": None, "v": 0, "live": 5})

    def test_resting_only_when_the_agent_freshly_reports_down(self):
        now = time.time()

        def resting(status="RUNNING", ping=None, boot_ago=3600, **guest):
            self.load(status=status)
            self.ping = ping
            self.api.guest = state(guest.pop("at", now), **guest)
            self.api.inst["lastStartTimestamp"] = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - boot_ago))
            got = {self.get("/api/status", role)[1]["resting"] for role in ROLES}
            self.assertEqual(len(got), 1)   # the same for every role
            return got.pop()

        self.assertIs(resting(down=True), True)
        self.assertIs(resting(down=True, map={"state": "drawing", "at": 5}), True)
        self.assertIs(resting(), False)                                   # the server is up (or starting)
        self.assertIs(resting(down=False), False)
        for v in ("true", 1, "yes", None, [True]):
            self.assertIs(resting(down=v), False, v)                      # only JSON true
        self.assertIs(resting(down=True, at=now - self.main.STATE_FRESH - 5), False)   # a stale report
        self.assertIs(resting(down=True, at=now - 30, boot_ago=5), False)              # from before this boot
        self.assertIs(resting(down=True, ping={"online": 0, "max": 10, "version": "1.20.1"}), False)   # it answers
        for status in ("TERMINATED", "STOPPING", "PROVISIONING", "STAGING"):
            self.assertIs(resting(status=status, down=True), False, status)
        self.load(status="RUNNING")   # no report at all
        self.assertIs(self.get("/api/status")[1]["resting"], False)


# --------------------------------------------------------------------------
# Start
# --------------------------------------------------------------------------

class StartHandsOverThePolicy(PageBase):
    def set_world(self, world):
        for i in self.api.inst["metadata"]["items"]:
            if i["key"] == "mc-config":
                i["value"] = json.dumps(dict(json.loads(i["value"]), world=world))

    def set_policy(self, change):
        """Change the stored mc-map document (a function on the parsed one, or raw text)."""
        for i in self.api.inst["metadata"]["items"]:
            if i["key"] == "mc-map":
                if isinstance(change, str):
                    i["value"] = change
                else:
                    doc = json.loads(i["value"])
                    out = change(doc)
                    i["value"] = json.dumps(doc if out is None else out)

    def start_again(self, role="owner"):
        self.api.inst["status"] = "TERMINATED"
        code, out = self.post("/api/start", role)
        self.assertEqual(code, 200, out)

    def test_a_start_writes_the_upload_policy(self):
        for role in ROLES:
            self.load()
            before = time.time()
            code, out = self.post("/api/start", role)
            self.assertEqual(code, 200, out)
            doc = json.loads(self.api.meta("mc-map"))
            self.assertEqual(set(doc), {"v", "bucket", "world", "prefix", "exp", "png", "json"})
            self.assertEqual((doc["v"], doc["bucket"], doc["world"], doc["prefix"]), (2, BUCKET, "world", "maptiles/world/"))
            self.assertTrue(before - 1 + maps.POLICY_SECONDS <= doc["exp"] <= time.time() + maps.POLICY_SECONDS)
            self.assertLessEqual(doc["exp"] - before, 2 * 86400)
            day = time.strftime("%Y%m%d", time.gmtime(doc["exp"] - maps.POLICY_SECONDS))
            for kind, ctype in KINDS.items():
                self.assertEqual((doc[kind]["type"], doc[kind]["max_bytes"]), (ctype, 1_000_000))
                cond = conditions(doc, kind)
                self.assertIn({"bucket": BUCKET}, cond)
                self.assertEqual(key_rule(cond), "maptiles/world/")
                self.assertIn({"Content-Type": ctype}, cond)
                self.assertIn(["content-length-range", 1, 1_000_000], cond)
                self.assertEqual(doc[kind]["fields"]["x-goog-credential"], f"{SA}/{day}/auto/storage/goog4_request")
                self.assertEqual(doc[kind]["fields"]["x-goog-signature"], "abcd")
            # Signed by the page's own account, over exactly the two policies that are handed over.
            self.assertEqual(len(self.signed), 2)
            self.assertEqual(sorted(self.signed), sorted(doc[kind]["fields"]["policy"].encode() for kind in KINDS))
            # In place before the VM is started, and nothing else in the metadata was disturbed.
            tails = [c[1] for c in self.api.calls if c[0] == "POST"]
            self.assertLess(tails.index("/setMetadata"), tails.index("/start"))
            self.assertEqual(json.loads(self.api.meta("mc-config")), SECOND)
            self.assertEqual(self.api.meta("startup-script"), "#!/bin/bash\necho hi")
            self.assertIsNone(self.api.meta("mc-wake"))
            # Stored compactly, as the agent reads it.
            self.assertEqual(self.api.meta("mc-map"), json.dumps(doc, separators=(",", ":"), sort_keys=True))

    def test_the_policy_is_for_the_world_being_started(self):
        self.set_world("second")
        self.assertEqual(self.post("/api/start", "friend")[0], 200)
        doc = json.loads(self.api.meta("mc-map"))
        self.assertEqual((doc["v"], doc["world"], doc["prefix"]), (2, "second", "maptiles/second/"))
        for kind in KINDS:
            prefix = key_rule(conditions(doc, kind))
            self.assertEqual(prefix, "maptiles/second/")
            self.assertFalse("maptiles/world/map.json".startswith(prefix))   # the other world's map is out of its reach
        self.assertNotIn("maptiles/world/", base64.b64decode(doc["png"]["fields"]["policy"]).decode())
        self.assertEqual(len(self.signed), 2)

    def test_the_vm_accepts_the_policy_start_writes(self):
        self.main.sign_blob = lambda payload: self.signed.append(payload) or bytes(range(256))
        self.post("/api/start", "owner")
        raw = self.api.meta("mc-map")
        doc = json.loads(raw)
        got = load_agent().parse_map_policy(raw, time.time())
        self.assertEqual((got["bucket"], got["world"]), (BUCKET, "world"))
        for kind, ctype in KINDS.items():
            self.assertEqual(got[kind], {"type": ctype, "max_bytes": 1_000_000, "fields": doc[kind]["fields"]})

    def test_the_policy_is_not_sent_to_the_browser(self):
        code, out = self.post("/api/start", "owner")
        doc = json.loads(self.api.meta("mc-map"))
        text = json.dumps(out)
        for kind in KINDS:
            f = doc[kind]["fields"]
            for secret in (f["policy"], f["x-goog-signature"] + '"', "x-goog", "goog4_request", SA, BUCKET):
                self.assertNotIn(secret, text)
        for role in ROLES:
            for path in ("/api/status", "/api/map"):
                text = json.dumps(self.get(path, role)[1])
                for secret in (doc["png"]["fields"]["policy"], doc["json"]["fields"]["policy"], "x-goog", SA, BUCKET):
                    self.assertNotIn(secret, text, (role, path))

    def test_a_policy_with_most_of_its_life_left_is_kept(self):
        self.post("/api/start", "owner")
        self.assertEqual(len(self.signed), 2)
        first = self.api.meta("mc-map")
        for role in ROLES:
            self.start_again(role)
        self.assertEqual(len(self.signed), 2)        # still good: Start doesn't sign or write again
        self.assertEqual(self.api.meta("mc-map"), first)
        self.assertEqual(self.api.wrote("mc-map"), 1)
        # Just over half its life left (a day and a bit of two days): still kept.
        self.set_policy(lambda d: d.update(exp=int(time.time()) + maps.POLICY_SECONDS // 2 + 60))
        kept = self.api.meta("mc-map")
        self.start_again()
        self.assertEqual((len(self.signed), self.api.meta("mc-map")), (2, kept))

    def test_on_a_long_session_the_policy_is_replaced_before_it_runs_out(self):
        # (review) It was only signed at Start: after a day or two of running the map stopped updating, quietly.
        self.post("/api/start", "owner")
        self.api.inst["status"] = "RUNNING"
        self.assertEqual((len(self.signed), self.api.wrote("mc-map")), (2, 1))
        self.get("/api/status", "friend")                             # plenty of time left: nothing
        self.assertEqual((len(self.signed), self.api.wrote("mc-map")), (2, 1))
        self.main._map_tick[0] = 0
        self.set_policy(lambda d: d.update(exp=int(time.time()) + maps.POLICY_SECONDS // 4 + 600))
        self.get("/api/status", "friend")                             # just over half a day: still nothing
        self.assertEqual((len(self.signed), self.api.wrote("mc-map")), (2, 1))
        self.main._map_tick[0] = 0
        self.set_policy(lambda d: d.update(exp=int(time.time()) + maps.POLICY_SECONDS // 4 - 600))
        code, out = self.get("/api/status", "friend")
        self.assertEqual(code, 200)
        self.assertEqual((len(self.signed), self.api.wrote("mc-map")), (4, 2))
        self.assertGreater(json.loads(self.api.meta("mc-map"))["exp"], time.time() + maps.POLICY_SECONDS - 60)
        self.assertNotIn("policy", json.dumps(out))
        # Looked at once in ten minutes, however many pages are open.
        self.set_policy(lambda d: d.update(exp=int(time.time()) + 60))
        for role in ROLES:
            self.get("/api/status", role)
        self.assertEqual((len(self.signed), self.api.wrote("mc-map")), (4, 2))
        self.assertEqual(self.main.MAP_TICK_SECONDS, 600)
        # A VM that is off is left alone (Start signs), and a signing problem never breaks the status.
        self.main._map_tick[0] = 0
        self.api.inst["status"] = "TERMINATED"
        self.get("/api/status", "owner")
        self.assertEqual(len(self.signed), 4)
        self.api.inst["status"] = "RUNNING"
        self.main._map_tick[0] = 0
        self.main.sign_blob = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no signing"))
        self.assertEqual(self.get("/api/status", "owner")[0], 200)

    def test_a_policy_that_will_not_do_is_replaced(self):
        half = maps.POLICY_SECONDS // 2
        self.assertEqual(half, 86400)
        v1 = {"v": 1, "bucket": BUCKET, "prefix": "maptiles/", "max_bytes": 2_000_000, "exp": int(time.time()) + 6 * 86400,
              "fields": {"policy": "eA==", "x-goog-signature": "abcd"}}
        cases = {
            "half its life gone": lambda d: d.update(exp=int(time.time()) + half - 60),
            "exactly half left": lambda d: d.update(exp=int(time.time()) + half - 1),
            "expired": lambda d: d.update(exp=int(time.time()) - 5),
            "no expiry": lambda d: d.pop("exp") and None,
            "an expiry that is not a number": lambda d: d.update(exp="%d" % (time.time() + 2 * 86400)),
            "another bucket": lambda d: d.update(bucket="another"),
            "another world": lambda d: d.update(world="second", prefix="maptiles/second/"),
            "no world": lambda d: d.pop("world") and None,
            "the old version": lambda d: v1,
            "the old version with days left and this world": lambda d: dict(v1, world="world"),
            "version 2 as text": lambda d: d.update(v="2"),
            "version 3": lambda d: d.update(v=3),
            "not json": "{not json",
            "not an object": "[2]",
            "null": "null",
            "empty": "",
        }
        self.post("/api/start", "owner")
        for name, change in cases.items():
            with self.subTest(name):
                self.start_again()                   # a good one is in place, and kept
                before = len(self.signed)
                self.start_again()
                self.assertEqual(len(self.signed), before)
                self.set_policy(change)
                self.start_again()
                self.assertEqual(len(self.signed), before + 2)       # two fresh signatures
                doc = json.loads(self.api.meta("mc-map"))
                self.assertEqual((doc["v"], doc["bucket"], doc["world"], doc["prefix"]), (2, BUCKET, "world", "maptiles/world/"))
                self.assertGreater(doc["exp"] - time.time(), maps.POLICY_SECONDS - 60)
                self.assertEqual(set(doc), {"v", "bucket", "world", "prefix", "exp", "png", "json"})
        self.assertEqual([i["key"] for i in self.api.inst["metadata"]["items"]].count("mc-map"), 1)

    def test_a_world_switch_between_sessions_gets_its_own_policy(self):
        self.post("/api/start", "owner")
        self.assertEqual(json.loads(self.api.meta("mc-map"))["world"], "world")
        self.set_world("second")
        self.start_again("friend")
        doc = json.loads(self.api.meta("mc-map"))
        self.assertEqual((doc["world"], doc["prefix"], len(self.signed)), ("second", "maptiles/second/", 4))
        self.start_again("friend")                   # and that one is kept for the next start on it
        self.assertEqual(len(self.signed), 4)
        self.set_world("world")                      # back again: the first world's policy is long gone
        self.start_again("friend")
        self.assertEqual((json.loads(self.api.meta("mc-map"))["world"], len(self.signed)), ("world", 6))

    def test_without_the_map_set_up_nothing_is_signed_or_written(self):
        for env in ({"EXPORT_BUCKET": ""}, {"PAGE_SA": ""}):
            self.load(**env)
            self.main.sign_blob = lambda payload: self.fail("signed without a bucket")
            code, out = self.post("/api/start")
            self.assertEqual(code, 200)
            self.assertIsNone(self.api.meta("mc-map"))
            self.assertIn(("POST", "/start", None), self.api.calls)

    def test_start_still_succeeds_if_signing_fails(self):
        for exc in ("ComputeError", "NotFound", "OpTimeout", RuntimeError, KeyError, ValueError, AssertionError):
            for role in ROLES:
                self.load()
                err = getattr(self.main, exc)("signBlob: HTTP 403") if isinstance(exc, str) else exc("signBlob broke")

                def refuse(payload, err=err):
                    raise err
                self.main.sign_blob = refuse
                logged = []
                self.main.log_event = lambda level, msg: logged.append((level, msg))
                code, out = self.post("/api/start", role)
                self.assertEqual(code, 200, (exc, out))
                self.assertTrue(out["message"].startswith("Starting."))
                self.assertIn(("POST", "/start", None), self.api.calls)
                self.assertIsNone(self.api.meta("mc-map"))
                self.assertEqual(self.api.wrote("mc-map"), 0)
                self.assertEqual([lv for lv, _ in logged], ["warn"])
                self.assertNotIn("403", logged[0][1])   # the kind of error, not its text

    def test_start_still_succeeds_if_the_metadata_write_fails(self):
        for role in ROLES:
            self.load()
            self.api.fail_metadata_key = "mc-map"
            code, out = self.post("/api/start", role)
            self.assertEqual(code, 200, out)
            self.assertTrue(out["message"].startswith("Starting."))
            self.assertIn(("POST", "/setMetadata (refused)"), [c[:2] for c in self.api.calls])
            self.assertIn(("POST", "/start", None), self.api.calls)
            self.assertIsNone(self.api.meta("mc-map"))
            self.assertEqual(out["status"], "PROVISIONING")

    def test_start_still_succeeds_if_the_instance_cant_be_read_again_either(self):
        self.api.fail_metadata_key = "mc-map"
        real, n = self.api.__call__, [0]

        def flaky(method, url, timeout=15, **kw):
            if method == "GET" and url.endswith("/instances/mc"):
                n[0] += 1
                if n[0] == 2:   # the re-read after the failed write
                    raise self.main.ComputeError("GET mc: HTTP 503")
            return real(method, url, timeout, **kw)
        self.main._api = flaky
        code, out = self.post("/api/start", "owner")
        self.assertEqual(code, 200, out)
        self.assertIn(("POST", "/start", None), self.api.calls)

    def test_a_refused_start_writes_no_policy(self):
        self.api.inst["labels"] = {"mc-budget-lock": "true"}
        self.assertEqual(self.post("/api/start", "friend")[0], 403)
        self.load()
        self.api.inst["lastStartTimestamp"] = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())
        self.assertEqual(self.post("/api/start", "friend")[0], 429)   # the cooldown
        self.assertEqual((self.signed, self.api.meta("mc-map")), ([], None))
        for key in (None, "wrong"):
            out, code, _ = self.request("POST", "/api/start", "owner", key)
            self.assertEqual(code, 404)
        self.assertEqual(self.signed, [])


class StartWakesTheServer(PageBase):
    def down(self, **guest):
        self.load(status="RUNNING")
        self.api.guest = state(time.time(), down=True, **guest)

    def wake(self):
        raw = self.api.meta("mc-wake")
        return json.loads(raw) if raw else None

    def test_start_while_the_server_is_down_writes_the_wake_key(self):
        for role in ROLES:
            self.down(map={"state": "drawing", "at": 5})
            before = int(time.time())
            code, out = self.post("/api/start", role)
            self.assertEqual((code, out["waking"], out["message"]), (200, True, "Starting the server again."), role)
            w = self.wake()
            self.assertEqual(set(w), {"v", "at"})
            self.assertEqual(w["v"], 1)
            self.assertTrue(before <= w["at"] <= int(time.time()))
            self.assertEqual(self.api.meta("mc-wake"), json.dumps({"v": 1, "at": w["at"]}, separators=(",", ":")))
            self.assertEqual(self.main.parse_wake(self.api.meta("mc-wake")), w["at"])
            # The status rides along, as on any Start; the VM itself is left alone.
            self.assertEqual((out["status"], out["role"], out["resting"]), ("RUNNING", role, True))
            self.assertEqual(out["map"], {"on": True, "job": "drawing", "v": 0, "live": 0})
            self.assertFalse(any(c[1] in ("/start", "/stop", "/setLabels", "/setScheduling") for c in self.api.calls))
            self.assertEqual(self.signed, [])   # no new upload policy: the VM never stopped
            self.assertEqual(json.loads(self.api.meta("mc-config")), SECOND)
            self.assertNotEqual(out.get("message"), "Already running.")

    def test_a_second_start_within_30_seconds_does_not_rewrite_it(self):
        self.down()
        self.assertEqual(self.post("/api/start", "owner")[0], 200)
        first = self.api.meta("mc-wake")
        writes = [c for c in self.api.calls if c[1] == "/setMetadata"]
        self.assertEqual(len(writes), 1)
        for role in ROLES * 2:
            code, out = self.post("/api/start", role)
            self.assertEqual((code, out["waking"]), (200, True))
        self.assertEqual(self.api.meta("mc-wake"), first)
        self.assertEqual([c for c in self.api.calls if c[1] == "/setMetadata"], writes)
        # Still inside the 30 s: no write. Past it: written again with the time now.
        at = json.loads(first)["at"]
        for ago, rewritten in ((29, False), (31, True), (3600, True)):
            self.down()
            self.api.inst["metadata"]["items"].append({"key": "mc-wake", "value": json.dumps({"v": 1, "at": at - ago})})
            self.assertEqual(self.post("/api/start", "owner")[0], 200)
            self.assertEqual(self.api.wrote("mc-wake") == 1, rewritten, ago)
            self.assertEqual(self.wake()["at"] >= at, rewritten, ago)
            self.assertEqual([i["key"] for i in self.api.inst["metadata"]["items"]].count("mc-wake"), 1)

    def test_a_broken_wake_value_is_simply_replaced(self):
        for raw in ("", "x", "[]", "null", '{"v":2,"at":99999999999}', '{"v":1,"at":"soon"}', '{"v":1,"at":-5}',
                    '{"v":1}', '{"v":1,"at":true}', '{"v":1,"at":1e400}', "{" * 5000):
            self.assertEqual(self.main.parse_wake(raw), 0, raw)
            self.down()
            self.api.inst["metadata"]["items"].append({"key": "mc-wake", "value": raw})
            self.assertEqual(self.post("/api/start", "owner")[0], 200, raw)
            self.assertEqual(self.wake()["v"], 1)
            self.assertAlmostEqual(self.wake()["at"], time.time(), delta=5)
        self.assertEqual(self.main.parse_wake(None), 0)
        self.assertEqual(self.main.parse_wake('{"v":1,"at":1700000000}'), 1700000000)

    def forget_wake(self):
        self.api.inst["metadata"]["items"] = [i for i in self.api.inst["metadata"]["items"] if i["key"] != "mc-wake"]

    def test_pressing_again_while_already_asked_costs_a_friend_nothing(self):
        self.down()
        for i in range(self.main.MAX_STARTS_PER_HOUR + 3):           # one request, pressed many times inside 30 s
            code, out = self.post("/api/start", "friend")
            self.assertEqual((code, out["waking"]), (200, True), i)
        self.assertEqual(len(self.main._starts), 1)                  # counted once
        self.assertEqual(self.api.wrote("mc-wake"), 1)
        # Even with the allowance used up: the request is already there, the press changes nothing.
        self.main._starts[:] = [time.time()] * self.main.MAX_STARTS_PER_HOUR
        self.assertEqual(self.post("/api/start", "friend")[0], 200)
        self.assertEqual(self.api.wrote("mc-wake"), 1)
        self.forget_wake()                                           # a new request is refused
        self.assertEqual(self.post("/api/start", "friend")[0], 429)
        self.assertIsNone(self.wake())

    def test_the_friend_hourly_cap_applies(self):
        self.down()
        cap = self.main.MAX_STARTS_PER_HOUR
        self.assertEqual(cap, 4)
        for i in range(cap):                         # each one a new request to wake (the last is no longer fresh)
            self.forget_wake()
            self.assertEqual(self.post("/api/start", "friend")[0], 200, i)
            self.assertEqual(len(self.main._starts), i + 1)
        self.forget_wake()
        code, out = self.post("/api/start", "friend")
        self.assertEqual(code, 429)
        self.assertRegex(out["error"], r"^The server has been started 4 times in the last hour\.")
        self.assertIsInstance(out["retry_at"], int)
        self.assertNotIn("waking", out)
        self.assertIsNone(self.wake())               # refused: nothing written
        # Staff have no limit.
        for role in ("moderator", "owner"):
            self.assertEqual(self.post("/api/start", role)[0], 200, role)
        self.assertIsNotNone(self.wake())
        # An hour on, a friend may again.
        self.main._starts[:] = [t - 3601 for t in self.main._starts]
        self.assertEqual(self.post("/api/start", "friend")[0], 200)

    def test_the_budget_lock_stops_a_wake_by_anyone_but_the_owner(self):
        refusal = {"error": "Monthly budget reached; the owner has to start it."}
        self.assertEqual(self.main.LOCK_LABEL, "mc-budget-lock")
        self.assertEqual({r for r in ROLES if self.main.may(r, "budget.override")}, {"owner"})
        for role in ("friend", "moderator"):
            self.down(map={"state": "drawing", "at": 5})
            self.api.inst["labels"] = {"mc-budget-lock": "true"}
            code, out = self.post("/api/start", role)
            self.assertEqual((code, out["error"]), (403, refusal["error"]), role)
            self.assertFalse({"waking", "status", "message", "retry_at"} & set(out), role)
            self.assertIsNone(self.wake(), role)                     # nothing asked of the agent
            self.assertEqual(self.api.wrote("mc-wake"), 0)
            self.assertFalse(any(c[1] in ("/setMetadata", "/start", "/setLabels") for c in self.api.calls), role)
            self.assertEqual(self.main._starts, [], role)            # and it isn't counted as a start
            self.assertEqual(self.signed, [])

    def test_the_owner_can_wake_through_the_budget_lock(self):
        self.down(map={"state": "drawing", "at": 5})
        self.api.inst["labels"] = {"mc-budget-lock": "true"}
        before = int(time.time())
        code, out = self.post("/api/start", "owner")
        self.assertEqual((code, out["waking"], out["message"]), (200, True, "Starting the server again."))
        self.assertTrue(before <= self.wake()["at"] <= int(time.time()))
        self.assertEqual(self.api.wrote("mc-wake"), 1)
        self.assertFalse(any(c[1] == "/start" for c in self.api.calls))
        # The owner having asked doesn't open it for anyone else, inside the 30 seconds or after.
        at = self.api.meta("mc-wake")
        for role in ("friend", "moderator"):
            self.assertEqual(self.post("/api/start", role)[0], 403, role)
        self.assertEqual((self.api.meta("mc-wake"), self.api.wrote("mc-wake")), (at, 1))

    def test_the_budget_lock_comes_before_the_hourly_cap(self):
        self.down()
        self.api.inst["labels"] = {"mc-budget-lock": "true"}
        self.main._starts[:] = [time.time()] * self.main.MAX_STARTS_PER_HOUR
        code, out = self.post("/api/start", "friend")
        self.assertEqual((code, out["error"]), (403, "Monthly budget reached; the owner has to start it."))
        self.assertNotIn("retry_at", out)
        self.assertEqual(len(self.main._starts), self.main.MAX_STARTS_PER_HOUR)

    def test_only_a_set_lock_counts(self):
        for labels in ({}, {"mc-budget-lock": "false"}, {"mc-budget-lock": ""}, {"other": "true"}, None):
            for role in ROLES:
                self.down()
                if labels is None:
                    self.api.inst.pop("labels", None)
                else:
                    self.api.inst["labels"] = dict(labels)
                code, out = self.post("/api/start", role)
                self.assertEqual((code, out.get("waking")), (200, True), (labels, role))
                self.assertIsNotNone(self.wake())

    def test_the_lock_does_not_turn_already_running_into_a_refusal(self):
        for role in ROLES:
            self.load(status="RUNNING")
            self.api.inst["labels"] = {"mc-budget-lock": "true"}
            self.api.guest = state(time.time())                      # the server is up: nothing to wake
            code, out = self.post("/api/start", role)
            self.assertEqual((code, out["message"]), (200, "Already running."), role)

    def test_never_a_cooldown_wait_for_a_wake(self):
        # The VM was started a moment ago (inside START_COOLDOWN): a friend can still wake the server.
        self.down()
        now = time.time()
        self.api.inst["lastStartTimestamp"] = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 60))
        self.api.guest = state(now, down=True)
        code, out = self.post("/api/start", "friend")
        self.assertEqual((code, out.get("waking")), (200, True), out)

    def test_wakes_and_starts_share_the_friends_allowance(self):
        self.down()
        self.main._starts[:] = [time.time()] * self.main.MAX_STARTS_PER_HOUR
        self.assertEqual(self.post("/api/start", "friend")[0], 429)
        self.assertIsNone(self.wake())

    def test_running_and_not_down_is_already_running(self):
        now = time.time()
        cases = {"up": state(now), "down false": state(now, down=False), "down not true": state(now, down="true"),
                 "no report": None, "stale report": state(now - self.main.STATE_FRESH - 5, down=True)}
        for name, guest in cases.items():
            for role in ROLES:
                self.load(status="RUNNING")
                self.api.guest = guest
                code, out = self.post("/api/start", role)
                self.assertEqual((code, out["message"]), (200, "Already running."), (name, role))
                self.assertNotIn("waking", out)
                self.assertIsNone(self.api.meta("mc-wake"), name)
                self.assertFalse(any(c[1] in ("/setMetadata", "/start") for c in self.api.calls), name)
                self.assertEqual(self.main._starts, [], name)   # and it costs a friend nothing

    def test_a_report_from_before_this_boot_wakes_nothing(self):
        now = time.time()
        self.load(status="RUNNING")
        self.api.guest = state(now - 30, down=True)
        self.api.inst["lastStartTimestamp"] = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(now - 5))
        code, out = self.post("/api/start", "owner")
        self.assertEqual(out["message"], "Already running.")
        self.assertIsNone(self.api.meta("mc-wake"))

    def test_a_vm_still_coming_up_is_not_asked_to_wake(self):
        for status in ("PROVISIONING", "STAGING"):
            self.load(status=status)
            self.api.guest = state(time.time(), down=True)
            code, out = self.post("/api/start", "owner")
            self.assertEqual((code, out["message"]), (200, "Already running."), status)
            self.assertIsNone(self.api.meta("mc-wake"))

    def test_a_friend_cannot_wake_without_the_key_or_past_what_start_allows(self):
        self.down()
        for key in (None, "wrong"):
            out, code, _ = self.request("POST", "/api/start", "owner", key)
            self.assertEqual((code, json.loads(out)), (404, NOT_FOUND))
        out, code, _ = self.request("GET", "/api/start", "owner")
        self.assertEqual(code, 404)
        self.assertIsNone(self.wake())
        self.assertEqual(self.api.calls, [])

    def test_only_the_pages_own_keys_can_be_written(self):
        inst = self.api.inst
        for key in ("mc-map", "mc-wake"):
            self.assertIn(key, (self.main.MAP_KEY, self.main.WAKE_KEY))
        for key in ("startup-script", "mc-agent-py", "mc-map-py", "mc-defaults", "ssh-keys", "enable-oslogin", "", "mc-wake ", "MC-WAKE"):
            with self.assertRaises(AssertionError):
                self.main.set_metadata_key(inst, key, "x")
        self.assertEqual(self.api.calls, [])


# --------------------------------------------------------------------------
# No seed
# --------------------------------------------------------------------------

# --------------------------------------------------------------------------
# Stop server: the agent stops the server, draws the map, switches the VM off
# --------------------------------------------------------------------------

class StopDrawsTheMap(PageBase):
    STAFF = ("moderator", "owner")
    ASKED = ("Stopping: the world is saved and the map drawn, then the server switches off (a few minutes). "
             "Start brings it straight back.")
    DIRECT = "Stopping (the world is saved first)."

    def up(self, status="RUNNING", stop_ago=None, wake_ago=None, env=None, **guest):
        """The VM on and its agent reporting just now (the server up, unless `guest` says otherwise)."""
        self.load(status=status, **(env or {}))
        self.now = int(time.time())
        self.api.guest = state(guest.pop("at", self.now), **guest)
        for key, ago in (("mc-stop", stop_ago), ("mc-wake", wake_ago)):
            if ago is not None:
                self.api.inst["metadata"]["items"].append({"key": key, "value": json.dumps({"v": 1, "at": self.now - ago})})
        self.kicks = []
        self.main.kick_logs = lambda: self.kicks.append("logs")
        self.main.kick_backup = lambda: self.kicks.append("backup")

    def stopped_directly(self):
        return [c[1] for c in self.api.calls if c[1] in ("/stop", "/start")] == ["/stop"]

    def test_stop_asks_the_agent_and_leaves_the_vm_alone(self):
        agent = load_agent()
        for role in self.STAFF:
            self.up()
            code, out = self.post("/api/stop", role)
            self.assertEqual((code, out["stopping"], out["message"]), (200, True, self.ASKED), role)
            self.assertIn("map", out["message"])
            raw = self.api.meta("mc-stop")
            doc = json.loads(raw)
            self.assertEqual((set(doc), doc["v"]), ({"v", "at"}, 1))
            self.assertTrue(self.now <= doc["at"] <= int(time.time()))
            self.assertEqual(raw, json.dumps({"v": 1, "at": doc["at"]}, separators=(",", ":")))
            self.assertEqual((self.main.parse_wake(raw), agent.parse_wake(raw)), (doc["at"], doc["at"]))   # as the agent reads it
            self.assertEqual(self.api.wrote("mc-stop"), 1)
            self.assertFalse(any(c[1] in ("/stop", "/start", "/setLabels", "/setScheduling") for c in self.api.calls))
            self.assertEqual(self.api.inst["status"], "RUNNING")
            # The status rides along, and says the server is on its way down.
            self.assertEqual((out["status"], out["role"], out["halting"], out["resting"]), ("RUNNING", role, True, False))
            self.assertEqual(sorted(self.kicks), ["backup", "logs"])  # the log tail and the backup marker, as on any stop
            self.assertEqual(json.loads(self.api.meta("mc-config")), SECOND)   # every other key stays as it is
            self.assertEqual([i["key"] for i in self.api.inst["metadata"]["items"]].count("mc-stop"), 1)
            self.assertEqual(self.signed, [])
        self.assertEqual((self.main.STOP_KEY, agent.STOP_KEY), ("mc-stop", "mc-stop"))
        self.assertEqual((self.main.STOP_WINDOW, agent.STOP_FRESH, self.main.STOP_GIVE_UP), (300, 300, 45))

    def test_a_friend_may_not_stop_and_nothing_is_asked(self):
        self.up()
        code, out = self.post("/api/stop", "friend")
        self.assertEqual(code, 403)
        self.assertNotIn("stopping", out)
        self.assertIsNone(self.api.meta("mc-stop"))
        self.assertFalse(any(c[1] in ("/stop", "/setMetadata") for c in self.api.calls))
        self.assertEqual(self.kicks, [])

    def test_no_key_no_stop(self):
        self.up()
        for key in (None, "wrong"):
            out, code, _ = self.request("POST", "/api/stop", "owner", key)
            self.assertEqual((code, json.loads(out)), (404, NOT_FOUND))
        self.assertIsNone(self.api.meta("mc-stop"))
        self.assertEqual(self.api.calls, [])

    def test_pressing_again_soon_after_changes_nothing(self):
        self.up()
        self.assertTrue(self.post("/api/stop", "owner")[1]["stopping"])
        first = self.api.meta("mc-stop")
        for role in self.STAFF * 3:
            code, out = self.post("/api/stop", role)
            self.assertEqual((code, out["stopping"], out["message"]), (200, True, self.ASKED))
        self.assertEqual((self.api.meta("mc-stop"), self.api.wrote("mc-stop")), (first, 1))
        self.assertFalse(self.stopped_directly())
        for ago in (1, 20, 40):                                       # still inside the 45 seconds
            self.up(stop_ago=ago)
            code, out = self.post("/api/stop", "owner")
            self.assertEqual((code, out.get("stopping")), (200, True), ago)
            self.assertEqual(self.api.wrote("mc-stop"), 0, ago)
            self.assertEqual(json.loads(self.api.meta("mc-stop"))["at"], self.now - ago)
            self.assertFalse(self.stopped_directly())

    def test_an_agent_that_did_not_act_is_not_waited_for_twice(self):
        for ago in (50, 100, 290):                                    # asked, and the server is still not down
            for role in self.STAFF:
                self.up(stop_ago=ago)
                code, out = self.post("/api/stop", role)
                self.assertEqual((code, out["message"]), (200, self.DIRECT), ago)
                self.assertNotIn("stopping", out)
                self.assertTrue(self.stopped_directly(), ago)         # the VM itself, as Stop always did
                self.assertEqual(self.api.wrote("mc-stop"), 0)
                self.assertEqual(out["status"], "STOPPING")
                self.assertEqual(sorted(self.kicks), ["backup", "logs"])

    def test_an_old_or_broken_request_is_replaced_by_a_new_one(self):
        for ago in (301, 3600, 10**6, -50, -5000):                    # long ago, or dated ahead of the clock
            self.up(stop_ago=ago)
            code, out = self.post("/api/stop", "owner")
            self.assertEqual((code, out.get("stopping")), (200, True), ago)
            self.assertEqual(self.api.wrote("mc-stop"), 1, ago)
            self.assertAlmostEqual(json.loads(self.api.meta("mc-stop"))["at"], time.time(), delta=5)
            self.assertFalse(self.stopped_directly())
        for raw in ("", "x", "[]", "null", '{"v":2,"at":99999999999}', '{"v":1,"at":"soon"}', '{"v":1,"at":-5}',
                    '{"v":1}', '{"v":1,"at":true}', "{" * 5000):
            self.up()
            self.api.inst["metadata"]["items"].append({"key": "mc-stop", "value": raw})
            code, out = self.post("/api/stop", "owner")
            self.assertEqual((code, out.get("stopping")), (200, True), raw)
            self.assertEqual(json.loads(self.api.meta("mc-stop"))["v"], 1)
            self.assertEqual([i["key"] for i in self.api.inst["metadata"]["items"]].count("mc-stop"), 1)
            self.assertFalse(self.stopped_directly())

    def test_without_the_map_the_vm_is_stopped_as_before(self):
        for env in ({"EXPORT_BUCKET": ""}, {"PAGE_SA": ""}):
            for role in self.STAFF:
                self.up(env=env)
                code, out = self.post("/api/stop", role)
                self.assertEqual((code, out["message"]), (200, self.DIRECT))
                self.assertNotIn("stopping", out)
                self.assertTrue(self.stopped_directly())
                self.assertIsNone(self.api.meta("mc-stop"))
                self.assertEqual(self.api.wrote("mc-stop"), 0)

    def test_without_a_fresh_report_the_vm_is_stopped_as_before(self):
        def direct(why):
            code, out = self.post("/api/stop", "owner")
            self.assertEqual((code, out["message"]), (200, self.DIRECT), why)
            self.assertNotIn("stopping", out)
            self.assertTrue(self.stopped_directly(), why)
            self.assertIsNone(self.api.meta("mc-stop"), why)
        self.up()
        self.api.guest = None                                         # the agent has said nothing (still booting, or broken)
        direct("no report")
        self.up(at=time.time() - 300 - 5)                             # it stopped reporting
        self.assertEqual(self.main.STATE_FRESH, 300)
        direct("stale")
        self.up(at=time.time() - 30)                                  # a report from before this boot
        self.api.inst["lastStartTimestamp"] = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() - 5))
        direct("before this boot")
        self.up()
        self.api.guest = "not json"
        direct("unreadable")

    def test_a_server_that_is_already_down_is_not_asked_to_stop(self):
        for guest in ({"down": True}, {"down": True, "map": {"state": "drawing", "at": 5}},
                      {"down": True, "map": {"state": "done", "at": 5}}):
            self.up(**guest)                                          # resting: Stop means "switch it off now"
            code, out = self.post("/api/stop", "owner")
            self.assertEqual((code, out["message"]), (200, self.DIRECT), guest)
            self.assertTrue(self.stopped_directly())
            self.assertIsNone(self.api.meta("mc-stop"))

    def test_a_vm_that_is_off_or_on_its_way_is_as_before(self):
        for status in ("TERMINATED", "STOPPING"):
            self.up(status=status)
            code, out = self.post("/api/stop", "owner")
            self.assertEqual((code, out["message"]), (200, "Already stopped."), status)
            self.assertEqual([c for c in self.api.calls if c[1] in ("/stop", "/setMetadata")], [])
            self.assertEqual(self.kicks, [])
        for status in ("PROVISIONING", "STAGING"):                    # no agent to ask yet
            self.up(status=status)
            code, out = self.post("/api/stop", "owner")
            self.assertEqual((code, out["message"]), (200, self.DIRECT), status)
            self.assertTrue(self.stopped_directly())
            self.assertIsNone(self.api.meta("mc-stop"))
            self.assertFalse(any("getGuestAttributes" in c[1] for c in self.api.calls))

    def test_start_then_stop_again_within_the_five_minutes(self):
        """Stop, Start a minute later (the server comes back), Stop again: what the page does now."""
        self.up(stop_ago=120, wake_ago=60)
        code, out = self.post("/api/stop", "owner")
        self.assertEqual(code, 200)
        # (review) The earlier request was answered by that Start: this press is a new one, asked of
        # the agent like any other (it used to be taken for a request the agent had ignored).
        self.assertTrue(out.get("stopping"))
        self.assertFalse(self.stopped_directly())
        self.assertEqual(self.api.wrote("mc-stop"), 1)

    def test_when_the_agent_cannot_be_asked_the_vm_is_stopped(self):
        # (review) A failed metadata write must not leave Stop doing nothing.
        self.up()
        real = self.main.set_metadata_key

        def fail(inst, key, value):
            if key == "mc-stop":
                raise RuntimeError("setMetadata refused")
            return real(inst, key, value)
        self.main.set_metadata_key = fail
        code, out = self.post("/api/stop", "owner")
        self.assertEqual(code, 200)
        self.assertTrue(self.stopped_directly())

    def test_only_the_pages_own_keys_can_be_written(self):
        self.up()
        inst = self.main.get_instance()
        with self.assertRaises(AssertionError):
            self.main.set_metadata_key(inst, "startup-script", "x")
        with self.assertRaises(AssertionError):
            self.main.set_metadata_key(inst, "mc-map-live", "x")      # terraform's, never the page's
        self.main.set_metadata_key(inst, self.main.STOP_KEY, '{"v":1,"at":5}')
        self.assertEqual(self.api.meta("mc-stop"), '{"v":1,"at":5}')

    def test_only_stop_server_writes_the_request(self):
        with open(os.path.join(FUNCTIONS, "main.py"), encoding="utf-8") as f:
            src = f.read()
        self.assertEqual(src.count("set_metadata_key(inst, STOP_KEY"), 1)   # not the budget stop, nor any other way down
        body = src[src.index("def budget_stop("):]
        self.assertNotIn("STOP_KEY", body[:body.index("\ndef ", 10)])

    # -- what the status says meanwhile --

    def halting(self, role="friend"):
        return self.get("/api/status", role)[1]["halting"]

    def test_a_stop_the_agent_never_acted_on_stops_the_vm_by_itself(self):
        # (review) One press and the page left open: nobody has to press Stop a second time.
        self.assertEqual((self.main.STOP_AUTO, self.main.STOP_WINDOW), (180, 300))
        for ago in (10, 100, 179):
            self.up(stop_ago=ago)
            self.assertIs(self.halting(), True)
            self.assertFalse(self.stopped_directly(), ago)
        for role in ROLES:                                            # (any open page will do: the Stop itself was a permitted one)
            self.up(stop_ago=200)
            self.assertIs(self.halting(role), True)
            self.assertTrue(self.stopped_directly(), role)
            self.assertEqual(self.kicks, ["logs", "backup"])
            self.assertEqual(self.api.wrote("mc-stop"), 0)
        for why, kw in (("the server went down: the map is being drawn", {"stop_ago": 200, "down": True}),
                        ("Start was pressed since", {"stop_ago": 200, "wake_ago": 100}),
                        ("too old to mean anything", {"stop_ago": 400}),
                        ("the agent is not answering (Stop goes to the VM at once then)", {"stop_ago": 200, "at": time.time() - 400})):
            self.up(**kw)
            self.halting()
            self.assertFalse(self.stopped_directly(), why)
        self.up(stop_ago=200)                                         # only GET /api/status does it
        self.get("/api/map", "owner")
        self.assertFalse(self.stopped_directly())

    def test_halting_while_the_agent_is_stopping_the_server(self):
        self.up()
        self.assertIs(self.halting(), False)                          # nobody asked
        self.up(stop_ago=10)
        self.assertEqual([self.halting(role) for role in ROLES], [True, True, True])   # the same for everyone
        self.up(stop_ago=10, wake_ago=3600)                           # an old Start changes nothing
        self.assertIs(self.halting(), True)
        self.up(stop_ago=290)
        self.assertIs(self.halting(), True)

    def test_not_halting(self):
        for why, kw in (("the request is too old", {"stop_ago": 301}), ("dated ahead of the clock", {"stop_ago": -50}),
                        ("Start was pressed after it", {"stop_ago": 60, "wake_ago": 30}),
                        ("Start in the same second", {"stop_ago": 60, "wake_ago": 60}),
                        ("the server is down already", {"stop_ago": 10, "down": True}),
                        ("the report is stale", {"stop_ago": 10, "at": time.time() - 305}),
                        ("the VM is off", {"stop_ago": 10, "status": "TERMINATED"}),
                        ("the VM is stopping", {"stop_ago": 10, "status": "STOPPING"})):
            self.up(**kw)
            self.assertIs(self.halting(), False, why)
        self.up(stop_ago=10)
        self.api.guest = None
        self.assertIs(self.halting(), False)
        for raw in ("", "x", "[]", '{"v":2,"at":%d}' % int(time.time()), '{"v":1,"at":"now"}'):
            self.up()
            self.api.inst["metadata"]["items"].append({"key": "mc-stop", "value": raw})
            self.assertIs(self.halting(), False, raw)

    def test_the_page_says_saving_while_halting(self):
        with open(os.path.join(FUNCTIONS, "static", "app.js"), encoding="utf-8") as f:
            app = f.read()
        # halting is the "saving" step of one STOPPING state (stopPhase in title.js), said before anything else.
        with open(os.path.join(FUNCTIONS, "static", "title.js"), encoding="utf-8") as f:
            title = f.read()
        self.assertIn('if (st.status === "RUNNING" && st.halting) return "saving";', title)
        self.assertIn('saving: "Saving the world. Then the map is drawn and the server switches off.",', app)
        plaque = app[app.index("function plaqueState() {"):]
        self.assertLess(plaque.index('if (sp) return ["STOPPING...", STOP_WORDS[sp], "stopping"];'), plaque.index('if (s === "RUNNING") {'))


class LiveSettings(unittest.TestCase):
    """terraform: how often, the most players, and the two metadata keys."""

    def read(self, name):
        with open(os.path.join(ROOT, name), encoding="utf-8") as f:
            return f.read()

    def variable(self, name):
        tf = self.read("variables.tf")
        start = tf.index(f'variable "{name}" {{')
        return tf[start:tf.index("\nvariable ", start + 1)]

    def test_minutes_between_updates(self):
        v = self.variable("map_live_minutes")
        self.assertRegex(v, r"type\s+= number")
        self.assertRegex(v, r"default\s+= 5\n")
        self.assertIn("var.map_live_minutes == 0 || (var.map_live_minutes >= 2 && var.map_live_minutes <= 60 "
                      "&& floor(var.map_live_minutes) == var.map_live_minutes)", v)
        self.assertIn("0 = only when the server stops", v)

    def test_the_most_players_for_a_pass(self):
        v = self.variable("map_live_max_players")
        self.assertRegex(v, r"type\s+= number")
        self.assertRegex(v, r"default\s+= 8\n")
        self.assertIn("var.map_live_max_players >= 1 && var.map_live_max_players <= 100 "
                      "&& floor(var.map_live_max_players) == var.map_live_max_players", v)

    def test_the_vm_is_told_and_the_agent_reads_it(self):
        agent, vm = load_agent(), self.read("vm.tf")
        self.assertIn("mc-map-live = jsonencode({ v = 1, minutes = var.map_live_minutes, max_players = var.map_live_max_players })", vm)
        self.assertEqual(agent.MAP_LIVE_KEY, "mc-map-live")
        # What jsonencode writes for the defaults, the smallest and the largest values, and for off.
        for minutes, most, want in ((5, 8, (5, 8)), (2, 1, (2, 1)), (60, 100, (60, 100)), (0, 8, (0, 0))):
            self.assertEqual(agent.parse_live('{"max_players":%d,"minutes":%d,"v":1}' % (most, minutes)), want)

    def test_an_apply_never_wipes_a_stop_request_and_owns_the_live_setting(self):
        vm = self.read("vm.tf")
        line = next(ln for ln in vm.splitlines() if "ignore_changes" in ln and "mc-config" in ln)
        for key in ("mc-config", "mc-export", "mc-roles", "mc-map", "mc-wake", "mc-stop", "mc-waypoints"):
            self.assertIn(f'metadata["{key}"]', line, key)
        self.assertNotIn('metadata["mc-map-live"]', line)             # terraform's own: a changed variable reaches the VM

    def test_the_page_is_told_how_often(self):
        self.assertRegex(self.read("page.tf"), r"MAP_LIVE_MINUTES\s+= tostring\(var\.map_live_minutes\)")
        main = load_main(MAP_LIVE_MINUTES="5")                        # tostring(5)
        self.addCleanup(lambda: os.environ.pop("MAP_LIVE_MINUTES", None))
        self.assertEqual(main.MAP_LIVE_MINUTES, 5)


class TwoSets(PageBase):
    """The live passes upload beside the set from the last pass after a session
    (maptiles/<world>/live/); the page gives everyone the newer of the two."""

    LIVE_AT = 1700000900
    NEW = zlib.crc32(TILE_2)            # a tile's version is the checksum of its bytes

    def setUp(self):
        super().setUp()
        # A live pass since the session's set: the tile at 0,0 was redrawn (TILE_2 now), a region
        # at 9,9 is new, and someone built a portal.
        dims = index()["dims"]
        dims["over"] = {"at": self.LIVE_AT, "tiles": {"0": {"0_0": self.NEW, "-1_2": 9, "5_5": 1, "9_9": self.NEW}, "1": {"0_0": self.NEW}}}
        self.bucket.update({
            "maptiles/world/live/map.json": json.dumps(index(dims, at=self.LIVE_AT)).encode(),
            "maptiles/world/live/markers.json": json.dumps(dict(MARKERS, at=self.LIVE_AT, over={
                "portals": [[100, 70, -200], [900, 64, 900]], "beds": [[12, 65, 40]]})).encode(),
            "maptiles/world/live/over/0/0_0.png": TILE_2, "maptiles/world/live/over/0/9_9.png": TILE_2,
            "maptiles/world/live/over/1/0_0.png": TILE_2})

    def test_a_pins_height_comes_from_the_set_its_tile_is_in(self):
        heights = lambda: [n for n in self.reads if "/h/" in n]
        live, new = heights_png({(10, 20): 91}), heights_png({(5, 5): 12})
        self.bucket.update({"maptiles/world/over/h/0_0.png": HEIGHTS, "maptiles/world/over/h/-1_2.png": HEIGHTS_2,
                            "maptiles/world/live/over/h/0_0.png": live, "maptiles/world/live/over/h/9_9.png": new,
                            "maptiles/world/live/over/h/-1_2.png": heights_png({(511, 5): 7})})
        self.assertEqual(self.main.map_height("world", "overworld", 10, 20), 91)                 # redrawn by a live pass: its heights
        self.assertEqual(self.main.map_height("world", "overworld", 9 * 512 + 5, 9 * 512 + 5), 12)   # a region only the live set has
        self.assertEqual(self.main.map_height("world", "overworld", -1, 1029), 201)              # not redrawn: the session's, never the live folder's
        self.assertEqual(heights(), ["maptiles/world/live/over/h/0_0.png", "maptiles/world/live/over/h/9_9.png", "maptiles/world/over/h/-1_2.png"])
        # A live tile whose heights have not arrived (two uploads), or are not a heights file: the session's.
        for missing in (None, b"<html>", TILE[:40]):
            self.main._map_tiles.clear(); self.main._map_tile_bytes[0] = 0; self.main._map_no_height.clear(); del self.reads[:]
            self.bucket["maptiles/world/live/over/h/0_0.png"] = missing
            if missing is None:
                del self.bucket["maptiles/world/live/over/h/0_0.png"]
            self.assertEqual(self.main.map_height("world", "overworld", 10, 20), 74, missing)
            self.assertEqual(heights(), ["maptiles/world/live/over/h/0_0.png", "maptiles/world/over/h/0_0.png"], missing)
        # Only ever the two objects of a tile the index names.
        self.assertIsNone(self.main.map_height("world", "overworld", 3 * 512, 3 * 512))
        self.assertEqual(len(heights()), 2)

    def test_everyone_is_given_the_live_map(self):
        views = {role: self.get("/api/map", role)[1]["map"] for role in ROLES}
        for role, view in views.items():
            self.assertEqual(view["at"], self.LIVE_AT, role)
            self.assertEqual(view["dims"]["over"]["tiles"]["0"], {"0_0": self.NEW, "-1_2": 9, "5_5": 1, "9_9": self.NEW}, role)
            self.assertIn([900, 64, 900], view["markers"]["over"]["portals"], role)
        self.assertNotIn("beds", views["friend"]["markers"]["over"])      # (what friends never see is still not sent)
        for role in ROLES:
            self.assertEqual(self.tile(role, v=str(self.NEW))[:2], (TILE_2, 200), role)        # the redrawn tile, from the live set
            self.assertEqual(self.tile(role, x="9", z="9", v=str(self.NEW))[:2], (TILE_2, 200), role)
            self.assertEqual(self.tile(role, x="-1", z="2", v="9")[:2], (TILE_2, 200), role)   # not redrawn: the session's
        self.assertEqual(sorted(set(self.tile_reads())), ["maptiles/world/live/over/0/0_0.png", "maptiles/world/live/over/0/9_9.png",
                                                          "maptiles/world/over/0/-1_2.png"])

    def test_the_status_is_the_same_for_everyone_and_there_is_no_setting(self):
        self.load(status="RUNNING", MAP_LIVE_MINUTES="5")
        self.api.guest = state(time.time(), mapv=1700000950)
        for role in ROLES:
            out = self.get("/api/status", role)[1]
            self.assertEqual(out["map"], {"on": True, "job": None, "v": 1700000950, "live": 5}, role)
            self.assertNotIn("map_settings", out)
        # (the owner decided against a switch for friends) No endpoint, no permission, no stored key, no tab.
        self.assertEqual(self.post("/api/map/settings", "owner", {"friends_live": False})[0], 404)
        self.assertEqual(self.api.wrote("mc-map-set"), 0)
        self.assertEqual([p for p in self.main.PERMS if p in ("map.live", "map.settings")], [])
        self.assertFalse(hasattr(self.main, "MAP_SET_KEY"))
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for name in ("functions/static/index.html", "functions/static/app.js", "functions/static/map.js", "vm.tf"):
            with open(os.path.join(root, name)) as f:
                src = f.read()
            # (Server settings has a Map tab since: a world's spoilers and positions to friends,
            # tests/test_mapsettings.py. It has no switch for the live map.)
            for word in ("friends_live", "mapFriendsLive", "mc-map-set", "map.settings"):
                self.assertNotIn(word, src, (name, word))

    def test_a_live_tile_is_served_only_if_it_is_the_version_the_index_names(self):
        # (review) Index and tile are two uploads, made while people play.
        self.bucket["maptiles/world/live/over/0/0_0.png"] = TILE       # not the bytes the live index names
        for role in ROLES:
            self.assertEqual(self.tile(role, v=str(self.NEW))[1], 404, role)   # (the session's tile is not that version either)
        self.assertEqual(self.tile_reads()[:2], ["maptiles/world/live/over/0/0_0.png", "maptiles/world/over/0/0_0.png"])
        self.bucket["maptiles/world/over/0/0_0.png"] = TILE_2          # the session's folder has that very version: served
        self.assertEqual(self.tile("friend", v=str(self.NEW))[:2], (TILE_2, 200))
        self.bucket["maptiles/world/live/over/0/9_9.png"] = b"not a picture"
        self.assertEqual(self.tile("owner", x="9", z="9", v=str(self.NEW))[1], 404)
        self.assertEqual(self.main._map_tile_bytes[0], len(TILE_2))    # nothing but the good tile was kept

    def test_a_tile_the_sessions_pass_uploaded_before_its_index(self):
        # (review) The pass after a session uploads tiles first and its index last. Cut short, the
        # session's folder holds new tiles its index does not name; a live pass does not upload
        # those again. The session's tile is served if it is that very version.
        dims = json.loads(self.bucket["maptiles/world/live/map.json"])["dims"]
        dims["over"]["tiles"]["0"]["5_5"] = self.NEW                   # the live index names the new version ...
        self.bucket["maptiles/world/live/map.json"] = json.dumps(index(dims, at=self.LIVE_AT)).encode()
        self.bucket["maptiles/world/over/0/5_5.png"] = TILE_2          # ... which is in the session's folder, not the live one
        for role in ROLES:
            self.assertEqual(self.tile(role, x="5", z="5", v=str(self.NEW))[:2], (TILE_2, 200), role)
        self.assertEqual(self.tile_reads(), ["maptiles/world/live/over/0/5_5.png", "maptiles/world/over/0/5_5.png"])
        self.main._map_tiles.clear()
        self.bucket["maptiles/world/over/0/5_5.png"] = TILE            # another picture there: not served as if it were that version
        self.assertEqual(self.tile("owner", x="5", z="5", v=str(self.NEW))[1], 404)

    def test_after_a_session_its_pass_is_the_newer_one(self):
        # The pass after the server stops uploads the whole map to the session's set: newer than any live pass.
        dims = index()["dims"]
        dims["over"]["tiles"]["0"]["0_0"] = 71
        self.bucket["maptiles/world/map.json"] = json.dumps(index(dims, at=self.LIVE_AT + 500)).encode()
        self.bucket["maptiles/world/markers.json"] = json.dumps(dict(MARKERS, at=self.LIVE_AT + 500)).encode()
        for role in ROLES:
            view = self.get("/api/map", role)[1]["map"]
            self.assertEqual((view["at"], view["dims"]["over"]["tiles"]["0"]["0_0"]), (self.LIVE_AT + 500, 71), role)
            self.assertNotIn([900, 64, 900], view["markers"]["over"]["portals"])
            self.assertEqual(self.tile(role, v="71")[:2], (TILE, 200), role)
        self.assertEqual([n for n in self.tile_reads() if "/live/" in n], [])

    def test_a_new_world_whose_only_map_is_a_live_one(self):
        for name in [n for n in self.bucket if "/live/" not in n]:
            del self.bucket[name]
        for role in ROLES:
            self.assertEqual(self.get("/api/map", role)[1]["map"]["at"], self.LIVE_AT, role)
            self.assertEqual(self.tile(role, v=str(self.NEW))[:2], (TILE_2, 200), role)


class NoSeed(PageBase):
    """The map's own answers (the index, the markers, tiles, the status, the upload policy) never
    hold a world's seed. Its one way out, for a world whose owner allows spoilers, is
    GET /api/map/seed (tests/test_mapseed.py)."""

    SEEDED = dict(SECOND, worlds={"world": dict(SECOND["worlds"]["world"], seed="-4172144997902289642"),
                                  "second": dict(SECOND["worlds"]["second"], seed="glacier")})

    def seeded(self, status="RUNNING"):
        self.load(status=status, SHOW_POSITIONS_TO_FRIENDS="true")
        self.api.inst["metadata"]["items"] = [i for i in self.api.inst["metadata"]["items"] if i["key"] != "mc-config"]
        self.api.inst["metadata"]["items"].append({"key": "mc-config", "value": json.dumps(self.SEEDED)})
        now = time.time()
        self.ping = {"online": 2, "max": 10, "version": "1.20.1"}
        # A VM that tries to slip a seed into everything it reports or uploads.
        self.api.guest = state(now, seed="-4172144997902289642", map={"state": "done", "at": 5, "seed": "glacier"},
                               worlds=[{"name": "world", "mb": 1, "played": 1, "seed": "glacier"}])
        self.api.stats = dict(stats(now), seed="glacier")
        self.api.pos = {"v": 1, "at": int(now), "seed": "glacier", "players": [dict(p, seed="glacier") for p in POS]}
        self.bucket["maptiles/world/map.json"] = json.dumps(index(seed="-4172144997902289642")).encode()
        self.bucket["maptiles/world/markers.json"] = json.dumps(dict(MARKERS, seed="glacier")).encode()

    def test_the_map_answer_never_has_a_seed(self):
        for status in ("RUNNING", "TERMINATED"):
            self.seeded(status)
            for role in ROLES:
                code, out = self.get("/api/map", role)
                self.assertEqual(code, 200)
                self.assertIsNotNone(out["map"])
                self.assertNotIn("seed", {k.lower() for k in keys_of(out)}, role)
                text = json.dumps(out)
                for value in ("seed", "4172144997902289642", "glacier"):
                    self.assertNotIn(value, text, (role, value))
        for env in ({"EXPORT_BUCKET": ""}, {}):     # "off" and "none" too
            self.seeded()
            self.load(**env)
            self.bucket.clear()
            for role in ROLES:
                self.assertNotIn("seed", json.dumps(self.get("/api/map", role)[1]))

    def test_the_status_never_has_a_seed_for_friends_and_moderators(self):
        for status in ("RUNNING", "TERMINATED"):
            self.seeded(status)
            for role in ("friend", "moderator"):
                st = self.get("/api/status", role)[1]
                self.assertNotIn("seed", {k.lower() for k in keys_of(st)}, role)
                for value in ("seed", "4172144997902289642", "glacier"):
                    self.assertNotIn(value, json.dumps(st), (role, value))
                if status == "RUNNING":
                    self.assertEqual(len(st["positions"]), 2)   # the map parts are there, and clean

    def test_the_owners_status_has_seeds_only_in_the_world_settings(self):
        # The owner manages worlds (worlds.detail), and that list has carried each world's seed
        # since before the map. Nothing the map added to the status carries one.
        self.seeded()
        st = self.get("/api/status", "owner")[1]
        self.assertEqual([w["seed"] for w in st["worlds"]], ["-4172144997902289642", "glacier"])
        rest = {k: v for k, v in st.items() if k != "worlds"}
        self.assertNotIn("seed", {k.lower() for k in keys_of(rest)})
        for value in ("seed", "4172144997902289642", "glacier"):
            self.assertNotIn(value, json.dumps(rest), value)
        for part in ("map", "positions", "resting"):
            self.assertIn(part, rest)

    def test_start_and_the_tile_route_send_no_seed_either(self):
        self.seeded("TERMINATED")
        for role in ("friend", "moderator"):
            code, out = self.post("/api/start", role)
            self.assertNotIn("seed", json.dumps(out))
            self.api.inst["status"] = "TERMINATED"
        self.assertNotIn("glacier", self.api.meta("mc-map"))
        self.assertNotIn("4172144997902289642", self.api.meta("mc-map"))
        self.assertNotIn("seed", self.api.meta("mc-map"))
        out, code, headers = self.tile()
        self.assertEqual((code, out), (200, TILE))
        self.assertNotIn("seed", json.dumps(headers).lower())

    def test_the_map_code_reads_no_seed(self):
        with open(os.path.join(ROOT, "functions", "maps.py")) as f:
            maps_src = f.read()
        with open(os.path.join(ROOT, "functions", "main.py")) as f:
            main_src = f.read()
        section = main_src.split("# World map\n", 1)[1].split("# ---- HTTP plumbing", 1)[0]
        self.assertIn("def map_tile(role, args):", section)
        self.assertIn("def hand_over_map_policy(inst, least=None):", section)

        def code_of(src):
            """The source without comments and docstrings (they may say that there is no seed)."""
            src = re.sub(r'"""(?:.|\n)*?"""', "", src)
            return "\n".join(line.split("#", 1)[0] if '"' not in line.split("#", 1)[0] or line.count('"') % 2 == 0
                             else line for line in src.splitlines())
        # The seed's own functions aside (its one way out, tests/test_mapseed.py), no map code names a seed.
        for fn in ("seed_object", "clean_seed"):
            self.assertIn(f"def {fn}(", maps_src)
            maps_src = maps_src.split(f"def {fn}(", 1)[0] + "def " + maps_src.split(f"def {fn}(", 1)[1].split("\ndef ", 1)[1]
        maps_src = re.sub(r"(?m)^(MAX_SEED_BYTES|SEED_TEXT_RE|GAME_VERSION_RE) = .*\n", "", maps_src)
        for fn in ("forget_seed", "seed_world", "seed_version", "map_seed"):
            self.assertIn(f"def {fn}(", section)
            section = section.split(f"def {fn}(", 1)[0] + "def " + section.split(f"def {fn}(", 1)[1].split("\ndef ", 1)[1]
        section = re.sub(r"(?m)^(SEED_SWEEP_SECONDS|_seed_swept|_seed_there) = .*\n", "", section)
        sweep = section.split("def map_details(role):", 1)[1].split("    if not map_ready():", 1)[0]
        self.assertEqual(sorted(set(re.findall(r"\w*seed\w*", code_of(sweep), re.I))), ["SEED_SWEEP_SECONDS", "_seed_swept", "forget_seed"])
        section = section.replace(sweep, "\n")
        # "predicted" in the answer: whether there is a seed to give, and the game's version. Never the seed.
        said = section.split("def map_details(role):", 1)[1].split('        return 200, dict(out, why="off")\n', 1)[1].split("    index, markers = map_docs(world)", 1)[0]
        self.assertEqual(sorted(set(re.findall(r"\w*seed\w*", code_of(said), re.I))), ["seed_version"])
        self.assertIn('out["predicted"] = {"version": version}', said)
        section = section.replace(said, "\n")
        for name, src in (("maps.py", maps_src), ("main.py World map", section)):
            code = code_of(src)
            self.assertNotRegex(code, r"(?i)seed", name)
            self.assertNotIn("level.dat", code, name)
            self.assertNotIn("clean_world", code, name)
        # The other map additions to main.py: the cleaners and the status.
        for fn in ("clean_positions", "map_ready", "parse_wake"):
            body = main_src.split(f"def {fn}(", 1)[1].split("\ndef ", 1)[0]
            self.assertNotRegex(code_of(body), r"(?i)seed", fn)
        status_part = main_src.split('out["resting"] = ', 1)[1].split('out["can"] = permissions(role, cfg)', 1)[0]
        self.assertNotRegex(code_of(status_part), r"(?i)seed")
        # And maps.py stays pure: no network, no Google modules.
        self.assertEqual(sorted(re.findall(r"^(?:import|from) (\S+)", maps_src, re.M)),
                         ["base64", "datetime", "json", "re", "struct", "zlib"])    # zlib: a pin's y, from the heights tile


if __name__ == "__main__":
    unittest.main()
