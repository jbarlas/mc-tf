"""mc-agent's world map code: the upload policy, what may be uploaded and how, the map job's
place in the main loop, and the players' positions. Docker, the network and the metadata server
are all stand-ins here."""

import io
import json
import os
import re
import stat
import tempfile
import threading
import time
import unittest
import zlib
from unittest import mock

from helpers import load_agent

NOW = 1_800_000_000
FIELDS = {
    "policy": "eyJjb25kaXRpb25zIjpbXX0=" * 4,
    "x-goog-algorithm": "GOOG4-RSA-SHA256",
    "x-goog-credential": "page@test-project.iam.gserviceaccount.com/20270115/auto/storage/goog4_request",
    "x-goog-date": "20270115T000000Z",
    "x-goog-signature": "0123456789abcdef" * 32,
}


# The JSON policy is a different signed document from the PNG one: other policy text, other signature.
JSON_FIELDS = dict(FIELDS, **{"policy": "eyJqc29uIjp0cnVlLCJ4IjoxfQ==" * 4, "x-goog-signature": "fedcba9876543210" * 32})
KIND_FIELDS = {"png": FIELDS, "json": JSON_FIELDS}
TYPES = {"png": "image/png", "json": "application/json"}
PARSED = {"bucket": "test-project-mc-maps", "world": "world",
          "png": {"type": "image/png", "fields": FIELDS, "max_bytes": 1_000_000},
          "json": {"type": "application/json", "fields": JSON_FIELDS, "max_bytes": 1_000_000}}
GONE = object()


def policy_doc(world="world", **changes):
    """The page's version 2 policy document. png_<name>= / json_<name>= change one kind's entry
    (GONE takes the entry out); anything else changes the document itself."""
    doc = {"v": 2, "bucket": "test-project-mc-maps", "world": world, "prefix": f"maptiles/{world}/", "exp": NOW + 600,
           "png": {"type": "image/png", "max_bytes": 1_000_000, "fields": dict(FIELDS)},
           "json": {"type": "application/json", "max_bytes": 1_000_000, "fields": dict(JSON_FIELDS)}}
    for k, v in changes.items():
        kind, _, name = k.partition("_")
        where, k = (doc[kind], name) if kind in ("png", "json") and name else (doc, k)
        if v is GONE:
            del where[k]
        else:
            where[k] = v
    return doc


def old_policy_doc():
    """What the page wrote before (version 1): one policy for everything under maptiles/."""
    return {"v": 1, "bucket": "test-project-mc-maps", "prefix": "maptiles/", "exp": NOW + 600, "max_bytes": 2_000_000,
            "fields": dict(FIELDS)}


def fields(**changes):
    out = dict(FIELDS)
    for k, v in changes.items():
        k = k.replace("_", "-")
        if v is None:
            del out[k]
        else:
            out[k] = v
    return out


def write(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def parse_multipart(body, boundary):
    """[(name, value bytes)] of a multipart/form-data body, in order (and it must be well formed)."""
    mark = b"--" + boundary.encode()
    assert body.startswith(mark + b"\r\n") and body.endswith(b"\r\n" + mark + b"--\r\n"), "not closed properly"
    parts = body[len(mark) + 2:-len(mark) - 6].split(b"\r\n" + mark + b"\r\n")
    out = []
    for p in parts:
        head, _, value = p.partition(b"\r\n\r\n")
        m = re.match(rb'Content-Disposition: form-data; name="([^"]+)"', head)
        out.append((m.group(1).decode(), value))
    return out


class Policy(unittest.TestCase):
    """mc-map in the metadata is the page's word, but the agent checks all of it again."""

    @classmethod
    def setUpClass(cls):
        cls.a = load_agent()

    def parse(self, doc, now=NOW):
        return self.a.parse_map_policy(doc if isinstance(doc, (str, type(None))) else json.dumps(doc), now)

    def test_a_valid_policy(self):
        got = self.parse(policy_doc())
        self.assertEqual(got, PARSED)
        self.assertEqual(self.parse(policy_doc(png_max_bytes=self.a.MAP_FILE_MAX))["png"]["max_bytes"], 1_000_000)
        self.assertEqual(self.parse(policy_doc(json_max_bytes=1))["json"]["max_bytes"], 1)
        self.assertIsNotNone(self.parse(policy_doc(exp=NOW + 61)))
        self.assertIsNotNone(self.a.parse_map_policy(json.dumps(policy_doc(exp=int(time.time()) + 600))))   # real clock
        self.assertEqual(self.a.MAP_FILE_MAX, 1_000_000)
        self.assertEqual(self.a.MAP_TYPES, TYPES)

    def test_expired_or_about_to(self):
        for exp in (NOW - 1, NOW, NOW + 30, NOW + 59, 0, -5):
            self.assertIsNone(self.parse(policy_doc(exp=exp)), exp)
        for exp in ("%d" % (NOW + 600), NOW + 600.5, True, None, [NOW + 600]):
            self.assertIsNone(self.parse(policy_doc(exp=exp)), exp)
        self.assertIsNone(self.parse(policy_doc(exp=GONE)))

    def test_not_json_or_not_a_policy(self):
        for raw in (None, "", "{", "not json", "[]", "5", "null", '"maptiles/"', json.dumps([policy_doc()])):
            self.assertIsNone(self.parse(raw), raw)
        for raw in (5, b"{}", ["x"], {"v": 2}, True):                # not text at all: no policy, and no exception
            self.assertIsNone(self.a.parse_map_policy(raw, NOW), raw)
        for v in (0, 1, 3, "2", None, 2.5, [2]):
            self.assertIsNone(self.parse(policy_doc(v=v)), v)
        self.assertIsNone(self.parse(policy_doc(v=GONE)))

    def test_the_old_one_policy_for_everything_is_refused(self):
        self.assertIsNone(self.parse(old_policy_doc()))
        self.assertIsNone(self.parse(dict(old_policy_doc(), v=2)))                    # nor with a new number on it
        self.assertIsNone(self.parse(dict(old_policy_doc(), v=2, world="world")))
        self.assertIsNone(self.parse(dict(policy_doc(), fields=dict(FIELDS), v=1)))

    def test_the_world(self):
        for world in ("two", "a1", "my-world-2", "x" * 32):
            got = self.parse(policy_doc(world))
            self.assertEqual((got["world"], sorted(got)), (world, ["bucket", "json", "png", "world"]), world)
        for world in ("", "a", "World", "-world", "wor ld", "world/", "a/b", "..", "world\n", "x" * 33, "wörld", None, 5,
                      ["world"], True):
            self.assertIsNone(self.parse(policy_doc(world=world, prefix=f"maptiles/{world}/")), world)
        doc = policy_doc()
        del doc["world"]
        self.assertIsNone(self.parse(doc))

    def test_the_prefix_is_that_worlds_folder_and_nothing_wider(self):
        for prefix in ("maptiles/", "maptiles", "maptiles/two/", "maptiles/world", "maptiles/world/over/", "maptiles/worl",
                       "maptiles/world//", "maptiles/world/../", "/maptiles/world/", "exports/", "exports/world/", "maps/world/",
                       "maptiles/../", "", None, "MAPTILES/world/", "maptiles/World/", "maptiles/world/\n", ["maptiles/world/"],
                       "world/"):
            self.assertIsNone(self.parse(policy_doc(prefix=prefix)), prefix)
        self.assertIsNone(self.parse(policy_doc(prefix=GONE)))
        self.assertIsNone(self.parse(policy_doc("two", prefix="maptiles/world/")))   # each way round
        self.assertIsNone(self.parse(policy_doc("world", prefix="maptiles/two/")))

    def test_wrong_bucket_shape(self):
        for bucket in ("", "ab", "Bad_Bucket", "UPPER-case", "a/b", "bucket/../other", "-starts-with-dash", "ends-with-dash-",
                       "has space", "bucket\n", "bucket?x=1", "bucket#frag", "x" * 64, "storage.googleapis.com/evil",
                       "b\r\nHost: evil.example", None, 5, ["bucket"]):
            self.assertIsNone(self.parse(policy_doc(bucket=bucket)), bucket)
        self.assertIsNotNone(self.parse(policy_doc(bucket="a1b")))
        self.assertIsNotNone(self.parse(policy_doc(bucket="x" * 63)))

    def test_both_kinds_are_needed_with_their_own_type(self):
        for kind in ("png", "json"):
            doc = policy_doc()
            del doc[kind]
            self.assertIsNone(self.parse(doc), kind)
            for entry in (None, [], "image/png", 5, {}, dict(FIELDS), [policy_doc()[kind]]):
                self.assertIsNone(self.parse(dict(policy_doc(), **{kind: entry})), (kind, entry))
            other = TYPES["json" if kind == "png" else "png"]
            for ctype in (other, "", None, "image/jpeg", "text/html", "application/octet-stream", TYPES[kind] + " ",
                          TYPES[kind].upper(), TYPES[kind] + "; charset=utf-8", TYPES[kind] + "\r\nX: y", [TYPES[kind]], 5):
                self.assertIsNone(self.parse(policy_doc(**{kind + "_type": ctype})), (kind, ctype))
            self.assertIsNone(self.parse(policy_doc(**{kind + "_type": GONE})), kind)
        doc = policy_doc()
        doc["png"], doc["json"] = doc["json"], doc["png"]                     # the two the wrong way round
        self.assertIsNone(self.parse(doc))

    def test_fields_missing_extra_or_odd(self):
        bad = [dict(FIELDS, key="maptiles/evil"), dict(FIELDS, acl="public-read"), dict(FIELDS, **{"x-goog-meta-a": "b"}),
               dict(FIELDS, **{"Content-Type": "text/html"}),
               dict(FIELDS, **{"success_action_redirect": "https://evil.example/"}), {}, None, "fields", [FIELDS]]
        bad += [fields(**{name: None}) for name in FIELDS]           # each one is needed
        bad += [fields(**{k: v}) for k, v in (
            ("policy", ""), ("policy", "short"), ("policy", "not base64 !!" * 4), ("policy", "A" * 6001),
            ("policy", FIELDS["policy"] + "\r\n--boundary"), ("policy", 5), ("policy", None and ""),
            ("x_goog_algorithm", "GOOG4-HMAC-SHA256"), ("x_goog_algorithm", "AWS4-HMAC-SHA256"),
            ("x_goog_credential", "someone/20270115/us/storage/goog4_request"),
            ("x_goog_credential", "a@b/20270115/auto/s3/aws4_request"),
            ("x_goog_credential", FIELDS["x-goog-credential"] + "\n"),
            ("x_goog_credential", 'a"b/20270115/auto/storage/goog4_request'),
            ("x_goog_date", "2027-01-15T00:00:00Z"), ("x_goog_date", "20270115T000000Z\n"), ("x_goog_date", 20270115),
            ("x_goog_signature", "ABCDEF" * 20), ("x_goog_signature", "ab" * 10), ("x_goog_signature", "zz" * 64),
            ("x_goog_signature", "ab" * 1025), ("x_goog_signature", ["ab" * 64]))]
        for kind in ("png", "json"):                                  # in either kind: the other being fine is not enough
            for f in bad:
                self.assertIsNone(self.parse(policy_doc(**{kind + "_fields": f})), (kind, f))
            self.assertIsNone(self.parse(policy_doc(**{kind + "_fields": GONE})), kind)

    def test_max_bytes(self):
        for kind in ("png", "json"):
            for mx in (0, -1, self.a.MAP_FILE_MAX + 1, 2_000_000, 10**8, 2**63, True, "1000000", 1000000.0, None, [1]):
                self.assertIsNone(self.parse(policy_doc(**{kind + "_max_bytes": mx})), (kind, mx))
            self.assertIsNone(self.parse(policy_doc(**{kind + "_max_bytes": GONE})), kind)
            for mx in (1, 5000, self.a.MAP_FILE_MAX):
                self.assertEqual(self.parse(policy_doc(**{kind + "_max_bytes": mx}))[kind]["max_bytes"], mx)

    def test_the_result_is_a_copy_of_only_what_is_used(self):
        doc = policy_doc(extra="ignored", url="https://evil.example/", max_bytes=10**9, fields={"acl": "public-read"},
                         png_url="https://evil.example/", json_extra=[1])
        got = self.parse(doc)
        self.assertEqual(got, PARSED)                                 # nothing else is carried along
        self.assertEqual(sorted(got), ["bucket", "json", "png", "world"])
        for kind in ("png", "json"):
            self.assertEqual(sorted(got[kind]), ["fields", "max_bytes", "type"])
            self.assertEqual(sorted(got[kind]["fields"]), sorted(FIELDS))
        self.assertNotEqual(got["png"]["fields"], got["json"]["fields"])


class Wake(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.a = load_agent()

    def test_parse_wake(self):
        self.assertEqual(self.a.parse_wake('{"v": 1, "at": 1800000000}'), 1800000000)
        self.assertEqual(self.a.parse_wake('{"v": 1, "at": 1, "more": "ignored"}'), 1)
        for raw in (None, "", "{", "garbage", "[]", "5", "null", '{"at": 1800000000}', '{"v": 2, "at": 1800000000}',
                    '{"v": 1}', '{"v": 1, "at": "1800000000"}', '{"v": 1, "at": 1800000000.5}', '{"v": 1, "at": true}',
                    '{"v": 1, "at": 0}', '{"v": 1, "at": -5}', '{"v": 1, "at": %d}' % 2**40, '{"v": 1, "at": [1]}',
                    '{"v": 1, "at": null}', '[{"v": 1, "at": 5}]'):
            self.assertEqual(self.a.parse_wake(raw), 0, raw)


class MapCase(unittest.TestCase):
    """An agent whose folders are in a temp folder and whose log goes to a list."""

    def setUp(self):
        self.a = load_agent()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = self.tmp.name
        self.a.MNT, self.a.MAPS, self.a.DATA, self.a.RUN_DIR = d, os.path.join(d, "maps"), os.path.join(d, "data"), d
        self.a.BUSY, self.a.ARMED = os.path.join(d, "busy"), os.path.join(d, "armed")
        self.out = os.path.join(self.a.MAPS, "world")
        os.makedirs(self.out)
        os.makedirs(self.a.DATA)
        self.logs = []
        self.a.log = self.logs.append

        def no_network(*a, **k):
            raise AssertionError("tests must not reach the metadata server")
        self.a.put_guest = no_network
        self.policy = self.a.parse_map_policy(json.dumps(policy_doc()), NOW)

    def tile(self, name, data=b"x"):
        write(os.path.join(self.out, name), data)


class MapFiles(MapCase):
    def test_only_tiles_and_the_two_json_files(self):
        good = ["over/0/0_0.png", "over/0/-1_12.png", "over/3/-999999_999999.png", "nether/1/5_-5.png", "end/2/0_0.png"]
        odd = ["over/4/0_0.png", "over/-1/0_0.png", "over/00/0_0.png", "other/0/0_0.png", "the_end/0/0_0.png",
               "over/0/evil.png", "over/0/0_0.png.tmp", "over/0/0_0.PNG", "over/0/0_0.jpg", "over/0/0_0.png\n",
               "over/0/1234567_0.png", "over/0/0_0_0.png", "over/0/+1_0.png", "over/0/ 0_0.png", "over/0/.0_0.png",
               "over/0/0_0.png.json", "over/0/sub/0_0.png", "over/0_0.png", "0_0.png", "state.json", "secret.txt",
               ".uploaded-world.json", "map.json.tmp", "markers.json.bak"]
        for n in good + odd:
            self.tile(n)
        names = self.a.map_files(self.out)
        self.assertEqual(names, ["over/0/-1_12.png", "over/0/0_0.png", "over/3/-999999_999999.png", "nether/1/5_-5.png",
                                 "end/2/0_0.png", "markers.json", "map.json"])     # the index last
        self.assertTrue(all(self.a.MAP_FILE_RE.fullmatch(n) for n in names))

    def test_an_empty_or_missing_folder(self):
        self.assertEqual(self.a.map_files(self.out), ["markers.json", "map.json"])
        self.assertEqual(self.a.map_files(os.path.join(self.tmp.name, "nope")), ["markers.json", "map.json"])

    def test_symlinked_folders_are_not_entered(self):
        elsewhere = os.path.join(self.tmp.name, "elsewhere")
        write(os.path.join(elsewhere, "0", "7_7.png"))
        write(os.path.join(elsewhere, "8_8.png"))
        os.symlink(elsewhere, os.path.join(self.out, "nether"))                  # a whole dimension
        os.makedirs(os.path.join(self.out, "end"))
        os.symlink(elsewhere, os.path.join(self.out, "end", "1"))                # one level
        self.tile("over/0/0_0.png")
        self.assertEqual(self.a.map_files(self.out), ["over/0/0_0.png", "markers.json", "map.json"])

    def test_the_name_pattern(self):
        ok = ("over/0/0_0.png", "nether/3/-12_7.png", "end/1/999999_-999999.png", "markers.json", "map.json")
        bad = ("over/0/0_0.png\n", "map.json\n", "state.json", "../map.json", "over/../map.json", "/etc/passwd",
               "over/0/../../../x.png", "over//0_0.png", "over/0/0_0.png/..", "maptiles/world/map.json", "over/0/0_0.json",
               "over/4/0_0.png", "Over/0/0_0.png", "over/0/0_0.png\x00", "", ".", "markers.json/", "over\\0\\0_0.png")
        for n in ok:
            self.assertTrue(self.a.MAP_FILE_RE.fullmatch(n), n)
        for n in bad:
            self.assertFalse(self.a.MAP_FILE_RE.fullmatch(n), repr(n))

    # -- heights: <dim>/h/<x>_<z>.png beside the Overworld's and the End's level-0 tiles --

    def test_the_name_pattern_takes_heights_for_the_overworld_and_the_end_only(self):
        ok = ("over/h/0_0.png", "over/h/-12_7.png", "end/h/0_0.png", "end/h/999999_-999999.png", "over/h/-999999_999999.png")
        bad = ("nether/h/0_0.png",                                   # under the roof there is no surface: never uploaded
               "over/h/x.json", "over/h/0_0.json", "over/h/map.json", "over/hh/0_0.png", "over/h0/0_0.png", "over/0h/0_0.png",
               "over/H/0_0.png", "over/h/../0/0_0.png", "over/h/../../map.json", "over/h/../..", "over/h/..", "over/h/",
               "over/h", "h/0_0.png", "h/over/0_0.png", "over/h/h/0_0.png", "over/h/0/0_0.png", "over/0/h/0_0.png",
               "over/h/0_0.png\n", "over/h/0_0.png\x00", "over/h/0_0.png/..", "over/h/0_0.PNG", "over/h/0_0.png.tmp",
               "over/h/1234567_0.png", "over/h/0_0_0.png", "over/h/+1_0.png", "over/h/ 0_0.png", "over/h/evil.png",
               "over/h/0_0.html", "over/h/0_0.svg", "over/h//0_0.png", "over\\h\\0_0.png", "the_end/h/0_0.png",
               "other/h/0_0.png", "maptiles/world/over/h/0_0.png", "/over/h/0_0.png", "over/4/0_0.png", "over/5/0_0.png",
               "over/a/0_0.png", "over/-/0_0.png", "over/[0-3h]/0_0.png", "over/*/0_0.png", "end/hh/0_0.png", "nether/H/0_0.png")
        for n in ok:
            self.assertTrue(self.a.MAP_FILE_RE.fullmatch(n), n)
        for n in bad:
            self.assertFalse(self.a.MAP_FILE_RE.fullmatch(n), repr(n))

    def test_heights_are_listed_with_the_tiles_and_before_the_two_json_files(self):
        for n in ("over/0/0_0.png", "over/3/0_0.png", "over/h/0_0.png", "over/h/-1_12.png", "nether/0/0_0.png",
                  "end/0/0_0.png", "end/h/0_0.png",
                  "nether/h/0_0.png",                                 # not the renderer's: left where it is
                  "over/h/evil.png", "over/h/0_0.json", "over/h/0_0.png.tmp", "over/h/sub/0_0.png", "over/hh/0_0.png",
                  "end/H/0_0.png", "h/0_0.png"):
            self.tile(n)
        names = self.a.map_files(self.out)
        self.assertEqual(names, ["over/0/0_0.png", "over/3/0_0.png", "over/h/-1_12.png", "over/h/0_0.png", "nether/0/0_0.png",
                                 "end/0/0_0.png", "end/h/0_0.png", "markers.json", "map.json"])
        self.assertTrue(all(self.a.MAP_FILE_RE.fullmatch(n) for n in names))
        self.assertEqual(names[-2:], ["markers.json", "map.json"])   # the index still last: it never names what isn't up yet
        self.assertEqual([n for n in names if n.startswith("nether/h")], [])

    # -- which block: <dim>/b/<x>_<z>.png beside every level-0 tile, the Nether's too --

    def test_the_name_pattern_takes_which_block_tiles_for_all_three_dimensions(self):
        ok = ("over/b/0_0.png", "nether/b/-12_7.png", "end/b/999999_-999999.png", "over/b/-999999_999999.png")
        bad = ("over/b/0_0.json", "over/b/map.json", "over/bb/0_0.png", "over/B/0_0.png", "over/b/../0/0_0.png", "over/b/../../map.json",
               "over/b/", "over/b", "b/0_0.png", "over/b/b/0_0.png", "over/b/0/0_0.png", "over/b/0_0.png\n", "over/b/0_0.png\x00",
               "over/b/0_0.PNG", "over/b/0_0.png.tmp", "over/b/1234567_0.png", "over/b/evil.png", "over/b//0_0.png",
               "the_nether/b/0_0.png", "other/b/0_0.png", "maptiles/world/over/b/0_0.png", "/over/b/0_0.png", "over/c/0_0.png",
               "over/[0-3hb]/0_0.png", "over/hb/0_0.png")
        for n in ok:
            self.assertTrue(self.a.MAP_FILE_RE.fullmatch(n), n)
        for n in bad:
            self.assertFalse(self.a.MAP_FILE_RE.fullmatch(n), repr(n))

    def test_which_block_tiles_are_listed_with_the_tiles_and_before_the_two_json_files(self):
        for n in ("over/0/0_0.png", "over/h/0_0.png", "over/b/0_0.png", "over/b/-1_12.png", "nether/0/0_0.png", "nether/b/0_0.png",
                  "end/b/3_3.png", "over/b/evil.png", "over/b/0_0.json", "over/b/sub/0_0.png", "over/bb/0_0.png", "b/0_0.png"):
            self.tile(n)
        names = self.a.map_files(self.out)
        self.assertEqual(names, ["over/0/0_0.png", "over/h/0_0.png", "over/b/-1_12.png", "over/b/0_0.png", "nether/0/0_0.png",
                                 "nether/b/0_0.png", "end/b/3_3.png", "markers.json", "map.json"])
        self.assertTrue(all(self.a.MAP_FILE_RE.fullmatch(n) for n in names))
        elsewhere = os.path.join(self.tmp.name, "elsewhere")
        write(os.path.join(elsewhere, "7_7.png"))
        os.makedirs(os.path.join(self.out, "end"), exist_ok=True)
        os.rename(os.path.join(self.out, "end", "b"), os.path.join(self.out, "end", "was"))
        os.symlink(elsewhere, os.path.join(self.out, "end", "b"))                # a link is not entered
        self.assertNotIn("end/b/7_7.png", self.a.map_files(self.out))

    def test_a_symlinked_heights_folder_is_not_entered(self):
        elsewhere = os.path.join(self.tmp.name, "elsewhere")
        write(os.path.join(elsewhere, "7_7.png"))
        self.tile("over/0/0_0.png")
        os.symlink(elsewhere, os.path.join(self.out, "over", "h"))               # the folder itself
        os.makedirs(os.path.join(self.out, "end"))
        os.symlink(elsewhere, os.path.join(self.out, "end", "h"))
        self.assertEqual(self.a.map_files(self.out), ["over/0/0_0.png", "markers.json", "map.json"])
        os.remove(os.path.join(self.out, "over", "h"))
        write(os.path.join(self.out, "over", "h"), b"a file, not a folder")
        self.assertEqual(self.a.map_files(self.out), ["over/0/0_0.png", "markers.json", "map.json"])

    def test_read_small(self):
        p = os.path.join(self.tmp.name, "f")
        write(p, b"12345")
        self.assertEqual(self.a.read_small(p, 5), b"12345")
        self.assertIsNone(self.a.read_small(p, 4))                   # too large
        write(p, b"")
        self.assertIsNone(self.a.read_small(p, 5))                   # empty
        self.assertIsNone(self.a.read_small(os.path.join(self.tmp.name, "missing"), 5))
        self.assertIsNone(self.a.read_small(self.tmp.name, 5000))    # a folder
        write(p, b"12345")
        os.symlink(p, p + ".link")
        self.assertIsNone(self.a.read_small(p + ".link", 5))         # never through a link
        os.mkfifo(p + ".fifo")
        self.assertIsNone(self.a.read_small(p + ".fifo", 5))         # and it doesn't wait for a writer


class PostBody(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.a = load_agent()

    def test_shape(self):
        data = bytes(range(256)) * 3 + b"\r\n--not-the-boundary\r\n"
        body = self.a.post_body(FIELDS, "maptiles/world/over/0/0_0.png", "image/png", data, "mcmapB0UNDARY")
        parts = parse_multipart(body, "mcmapB0UNDARY")
        self.assertEqual([n for n, _ in parts], ["key", "Content-Type", "policy", "x-goog-algorithm", "x-goog-credential",
                                                 "x-goog-date", "x-goog-signature", "file"])   # key first, the file last
        self.assertEqual(parts[0][1], b"maptiles/world/over/0/0_0.png")
        self.assertEqual(parts[1][1], b"image/png")                  # the form field the policy's condition is about
        self.assertEqual({n: v.decode() for n, v in parts[2:7]}, FIELDS)
        self.assertEqual(parts[7][1], data)                          # byte for byte
        self.assertIn(b'name="file"; filename="f"\r\nContent-Type: image/png\r\n\r\n', body)
        self.assertNotIn(b"octet-stream", body)
        self.assertEqual(body.count(b"--mcmapB0UNDARY"), 9)          # eight parts and the end

    def test_the_type_is_the_one_asked_for_in_both_places(self):
        body = self.a.post_body(JSON_FIELDS, "maptiles/world/map.json", "application/json", b"{}", "mcmapB")
        parts = parse_multipart(body, "mcmapB")
        self.assertEqual(parts[:2], [("key", b"maptiles/world/map.json"), ("Content-Type", b"application/json")])
        self.assertEqual({n: v.decode() for n, v in parts[2:7]}, JSON_FIELDS)
        self.assertIn(b'name="file"; filename="f"\r\nContent-Type: application/json\r\n\r\n{}\r\n--mcmapB--\r\n', body)
        self.assertEqual(body.count(b"Content-Type"), 2)             # the field's name and the file's header
        self.assertNotIn(b"image/png", body)


class FakeResponse:
    def __init__(self, status):
        self.status = status

    def read(self, n=-1):
        return b""


class FakeStorage:
    """Stands in for http.client.HTTPSConnection: answers with the next status in `answers` (204 after that)."""

    def __init__(self, answers=()):
        self.answers, self.requests, self.opened, self.closed = list(answers), [], 0, 0
        self.before = None                                           # called before each request, if set

    def connect(self):
        self.opened += 1
        return self

    def request(self, method, path, body=None, headers=None):
        if self.before:
            self.before()
        answer = self.answers.pop(0) if self.answers else 204
        if isinstance(answer, Exception):
            raise answer
        boundary = headers["Content-Type"].split("boundary=")[1]
        self.requests.append({"method": method, "path": path, "headers": headers, "body": body, "boundary": boundary,
                              "parts": parse_multipart(body, boundary)})
        self._answer = answer

    def getresponse(self):
        return FakeResponse(self._answer)

    def close(self):
        self.closed += 1

    def keys(self):
        return [r["parts"][0][1].decode() for r in self.requests]


class Upload(MapCase):
    def setUp(self):
        super().setUp()
        self.tile("over/0/0_0.png", b"tile one")
        self.tile("over/1/0_0.png", b"tile two")
        self.tile("nether/0/-1_-1.png", b"tile three")
        self.tile("markers.json", b'{"v":1}')
        self.tile("map.json", b'{"v":1,"dims":{}}')
        self.tile("state.json", b'{"v":1}')                          # mc-map's own notes: never uploaded
        self.stop = threading.Event()
        self.gcs = FakeStorage()
        self.all = ["maptiles/world/over/0/0_0.png", "maptiles/world/over/1/0_0.png", "maptiles/world/nether/0/-1_-1.png",
                    "maptiles/world/markers.json", "maptiles/world/map.json"]

    def upload(self, **kw):
        return self.a.upload_map("world", self.policy, self.out, self.stop, connect=self.gcs.connect, **kw)

    def record(self):
        with open(os.path.join(self.a.MAPS, ".uploaded-world.json")) as f:
            return json.load(f)

    def test_everything_goes_up_the_first_time(self):
        self.assertTrue(self.upload())
        self.assertEqual(self.gcs.keys(), self.all)                  # maptiles/<world>/<name>; map.json last
        self.assertEqual((self.gcs.opened, self.gcs.closed), (1, 1))  # one connection for all of them
        for r in self.gcs.requests:
            self.assertEqual((r["method"], r["path"]), ("POST", "/test-project-mc-maps/"))
            self.assertEqual(list(r["headers"]), ["Content-Type"])
            self.assertTrue(r["headers"]["Content-Type"].startswith("multipart/form-data; boundary=mcmap"))
            self.assertEqual([n for n, _ in r["parts"]], ["key", "Content-Type"] + sorted(FIELDS) + ["file"])
        self.assertEqual(self.gcs.requests[0]["parts"][7][1], b"tile one")
        self.assertEqual(self.gcs.requests[4]["parts"][7][1], b'{"v":1,"dims":{}}')
        self.assertIn("map: uploaded 5 file(s)", self.logs)

    def test_a_tile_goes_up_with_the_png_policy_and_the_json_files_with_the_other(self):
        self.assertTrue(self.upload())
        self.assertEqual(len(self.gcs.requests), 5)
        for r in self.gcs.requests:
            key = r["parts"][0][1].decode()
            kind = "png" if key.endswith(".png") else "json"
            self.assertTrue(key.endswith("." + kind), key)
            self.assertEqual(r["parts"][1], ("Content-Type", TYPES[kind].encode()), key)
            self.assertEqual({n: v.decode() for n, v in r["parts"][2:7]}, KIND_FIELDS[kind], key)   # that kind's signature
            self.assertIn(b'filename="f"\r\nContent-Type: ' + TYPES[kind].encode() + b"\r\n\r\n", r["body"])
        self.assertEqual([r["parts"][1][1] for r in self.gcs.requests],
                         [b"image/png"] * 3 + [b"application/json"] * 2)

    def test_heights_go_up_as_tiles_under_the_same_prefix_and_before_the_index(self):
        self.tile("over/h/0_0.png", b"heights one")
        self.tile("end/h/-3_4.png", b"heights two")
        self.tile("nether/h/-1_-1.png", b"never")                    # the Nether has none; one put there is not sent
        self.assertTrue(self.upload())
        keys = self.gcs.keys()
        self.assertEqual(keys, ["maptiles/world/over/0/0_0.png", "maptiles/world/over/1/0_0.png", "maptiles/world/over/h/0_0.png",
                                "maptiles/world/nether/0/-1_-1.png", "maptiles/world/end/h/-3_4.png",
                                "maptiles/world/markers.json", "maptiles/world/map.json"])
        prefix = policy_doc()["prefix"]
        for r in self.gcs.requests:
            key = r["parts"][0][1].decode()
            self.assertTrue(key.startswith(prefix), key)             # what the signed policy allows: nothing new was needed
            if "/h/" in key:
                self.assertEqual(r["parts"][1], ("Content-Type", b"image/png"), key)
                self.assertEqual({n: v.decode() for n, v in r["parts"][2:7]}, FIELDS, key)       # the PNG policy's signature
                self.assertIn(b'filename="f"\r\nContent-Type: image/png\r\n\r\n', r["body"])
        self.assertEqual(self.gcs.requests[2]["parts"][7][1], b"heights one")
        self.assertNotIn(b"never", b"".join(r["body"] for r in self.gcs.requests))
        self.assertEqual(self.a.MAP_TYPES["png"], "image/png")

    def test_which_block_tiles_go_up_as_tiles_under_the_same_prefix(self):
        self.tile("over/b/0_0.png", b"blocks one")
        self.tile("nether/b/-1_-1.png", b"blocks two")
        self.assertTrue(self.upload())
        keys = self.gcs.keys()
        self.assertEqual(keys, ["maptiles/world/over/0/0_0.png", "maptiles/world/over/1/0_0.png", "maptiles/world/over/b/0_0.png",
                                "maptiles/world/nether/0/-1_-1.png", "maptiles/world/nether/b/-1_-1.png",
                                "maptiles/world/markers.json", "maptiles/world/map.json"])
        prefix = policy_doc()["prefix"]
        for r in self.gcs.requests:
            key = r["parts"][0][1].decode()
            self.assertTrue(key.startswith(prefix), key)             # what the signed policy allows: nothing new was needed
            if "/b/" in key:
                self.assertEqual(r["parts"][1], ("Content-Type", b"image/png"), key)
                self.assertEqual({n: v.decode() for n, v in r["parts"][2:7]}, FIELDS, key)

    def test_a_policy_for_another_world_sends_nothing(self):
        other = self.a.parse_map_policy(json.dumps(policy_doc("two")), NOW)
        self.assertEqual(other["world"], "two")
        self.assertIs(self.a.upload_map("world", other, self.out, self.stop, connect=self.gcs.connect), False)
        self.assertEqual((self.gcs.requests, self.gcs.opened), ([], 0))            # not even a connection
        self.assertFalse(os.path.exists(os.path.join(self.a.MAPS, ".uploaded-world.json")))   # and nothing noted as sent
        self.assertFalse(os.path.exists(os.path.join(self.a.MAPS, ".uploaded-two.json")))
        self.assertTrue(self.upload())                                             # its own policy: all of it
        self.assertEqual(self.gcs.keys(), self.all)

    def test_at_most_so_many_files_in_one_job(self):
        self.assertEqual((self.a.MAP_JOB_FILES, self.a.MAP_JOB_BYTES), (3000, 150_000_000))
        self.a.MAP_JOB_FILES = 2
        self.assertIs(self.upload(), False)
        self.assertEqual(self.gcs.keys(), self.all[:2])
        self.assertEqual(sorted(self.record()), ["over/0/0_0.png", "over/1/0_0.png"])   # what went up stays noted
        self.assertIn("map upload: this session's limit reached", self.logs)
        self.assertIn("map: uploaded 2 file(s); the rest goes up next time", self.logs)
        self.assertEqual(self.gcs.closed, 1)
        self.gcs.requests.clear()
        self.assertIs(self.upload(), False)                                         # a later job carries on from there
        self.assertEqual(self.gcs.keys(), self.all[2:4])
        self.gcs.requests.clear()
        self.assertIs(self.upload(), True)                                          # the last one fits
        self.assertEqual(self.gcs.keys(), self.all[4:])
        self.assertEqual(len(self.record()), 5)
        self.gcs.requests.clear()
        self.a.MAP_JOB_FILES = 0
        self.assertIs(self.upload(), True)                                          # nothing new: no limit is met
        self.assertEqual(self.gcs.requests, [])

    def test_what_went_up_is_added_to_the_callers_count(self):
        count = {"files": 2, "bytes": 10}
        self.assertTrue(self.upload(count=count))
        size = sum(len(d) for d in (b"tile one", b"tile two", b"tile three", b'{"v":1}', b'{"v":1,"dims":{}}'))
        self.assertEqual(count, {"files": 2 + 5, "bytes": 10 + size})
        self.assertTrue(self.upload(count=count))                    # nothing new: nothing added
        self.assertEqual(count, {"files": 7, "bytes": 10 + size})
        self.tile("over/0/0_0.png", b"tile one, redrawn")
        self.gcs.answers = [204, 403]                                # the tile goes up, the index is refused
        self.tile("map.json", b'{"v":1,"dims":{"over":{}}}')
        self.assertIs(self.upload(count=count), False)
        self.assertEqual(count, {"files": 8, "bytes": 10 + size + len(b"tile one, redrawn")})   # only what really went

    def test_a_call_may_bring_its_own_limits(self):
        self.a.MAP_JOB_FILES = self.a.MAP_JOB_BYTES = 0              # the job's own limits are not looked at then
        count = {"files": 0, "bytes": 0}
        self.assertIs(self.upload(most=(2, 10**9), count=count), False)
        self.assertEqual(self.gcs.keys(), self.all[:2])
        self.assertEqual(count, {"files": 2, "bytes": 16})
        self.assertIn("map upload: this session's limit reached", self.logs)
        self.gcs.requests.clear()
        self.assertIs(self.upload(most=(10, 10 + 7 - 1)), False)     # bytes: "tile three" fits, markers.json would be one too many
        self.assertEqual(self.gcs.keys(), self.all[2:3])
        self.gcs.requests.clear()
        self.assertIs(self.upload(most=(0, 0)), False)               # nothing left of an allowance: nothing is sent
        self.assertIs(self.upload(most=(0, 10**9)), False)
        self.assertIs(self.upload(most=(-5, -5)), False)             # (an allowance overdrawn is none)
        self.assertEqual((self.gcs.requests, len(self.record())), ([], 3))
        self.assertIs(self.upload(most=(2, 7 + 17)), True)           # exactly what is left
        self.assertEqual(self.gcs.keys(), self.all[3:])
        self.a.MAP_JOB_FILES, self.a.MAP_JOB_BYTES = 3000, 150_000_000
        self.gcs.requests.clear()
        self.assertIs(self.upload(most=(0, 0)), True)                # nothing new: no limit is met
        self.assertEqual(self.gcs.requests, [])

    def test_without_its_own_limits_the_jobs_count(self):
        self.a.MAP_JOB_FILES = 1
        self.assertIs(self.upload(most=None), False)
        self.assertEqual(self.gcs.keys(), self.all[:1])

    def test_a_call_that_sent_nothing_says_nothing(self):
        self.assertTrue(self.upload())
        self.assertIn("map: uploaded 5 file(s)", self.logs)
        self.logs.clear()
        self.assertTrue(self.upload())                               # every few minutes, mostly with nothing new
        self.assertEqual(self.logs, [])
        self.stop.set()                                              # ... but a call cut short is said
        self.tile("over/0/0_0.png", b"again")
        self.assertIs(self.upload(), False)
        self.assertEqual(self.logs, ["map: uploaded 0 file(s); the rest goes up next time"])

    def test_exactly_the_limit_of_files_is_not_over_it(self):
        self.a.MAP_JOB_FILES = 5
        self.assertIs(self.upload(), True)
        self.assertEqual(self.gcs.keys(), self.all)
        self.assertNotIn("map upload: this session's limit reached", self.logs)

    def test_at_most_so_many_bytes_in_one_job(self):
        self.a.MAP_JOB_BYTES = 16                                     # "tile one" and "tile two" are 8 bytes each
        self.assertIs(self.upload(), False)
        self.assertEqual(self.gcs.keys(), self.all[:2])               # the third would make it 26
        self.assertEqual(self.record(), {"over/0/0_0.png": zlib.crc32(b"tile one"), "over/1/0_0.png": zlib.crc32(b"tile two")})
        self.assertIn("map upload: this session's limit reached", self.logs)
        self.gcs.requests.clear()
        self.a.MAP_JOB_BYTES = 10 + 7 + 17                            # the three that are left, to the byte
        self.assertIs(self.upload(), True)
        self.assertEqual(self.gcs.keys(), self.all[2:])
        self.assertEqual(len(self.record()), 5)

    def test_a_file_larger_than_the_whole_jobs_bytes_stops_it(self):
        self.a.MAP_JOB_BYTES = 7
        self.assertIs(self.upload(), False)
        self.assertEqual((self.gcs.requests, self.gcs.opened), ([], 0))
        self.assertEqual(self.record(), {})

    def test_each_upload_has_its_own_boundary_that_is_not_in_the_data(self):
        self.tile("over/0/1_1.png", os.urandom(50_000))
        self.assertTrue(self.upload())
        seen = set()
        for r in self.gcs.requests:
            b = r["boundary"]
            self.assertRegex(b, r"^mcmap[0-9a-f]{24}\Z")
            self.assertNotIn(b.encode(), r["parts"][7][1])
            self.assertEqual(r["body"].count(b"--" + b.encode()), 9)
            seen.add(b)
        self.assertEqual(len(seen), len(self.gcs.requests))

    def test_the_record_is_kept_beside_the_map_folder(self):
        self.upload()
        rec = self.record()
        self.assertEqual(sorted(rec), sorted(n[len("maptiles/world/"):] for n in self.all))
        self.assertEqual(rec["over/0/0_0.png"], zlib.crc32(b"tile one"))
        path = os.path.join(self.a.MAPS, ".uploaded-world.json")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertNotIn(".uploaded-world.json", os.listdir(self.out))   # not in the folder mc-map can write to

    def test_only_what_changed_goes_up_the_second_time(self):
        self.upload()
        self.gcs.requests.clear()
        self.assertTrue(self.upload())
        self.assertEqual(self.gcs.keys(), [])
        self.assertEqual(self.gcs.opened, 1)                         # no connection at all for nothing
        self.tile("over/1/0_0.png", b"tile two, redrawn")
        self.tile("map.json", b'{"v":1,"dims":{"over":{}}}')
        self.tile("end/0/3_3.png", b"new tile")
        self.assertTrue(self.upload())
        self.assertEqual(self.gcs.keys(), ["maptiles/world/over/1/0_0.png", "maptiles/world/end/0/3_3.png", "maptiles/world/map.json"])
        self.gcs.requests.clear()
        self.assertTrue(self.upload())
        self.assertEqual(self.gcs.keys(), [])

    def test_worlds_have_separate_records_and_keys(self):
        self.upload()
        other = os.path.join(self.a.MAPS, "two")
        write(os.path.join(other, "over", "0", "0_0.png"), b"tile one")
        self.gcs.requests.clear()
        policy = self.a.parse_map_policy(json.dumps(policy_doc("two")), NOW)       # each world needs its own policy
        self.assertTrue(self.a.upload_map("two", policy, other, self.stop, connect=self.gcs.connect))
        self.assertEqual(self.gcs.keys(), ["maptiles/two/over/0/0_0.png"])
        self.assertTrue(os.path.isfile(os.path.join(self.a.MAPS, ".uploaded-two.json")))
        self.assertEqual(len(self.record()), 5)                                      # the first world's record is untouched

    def test_a_broken_record_means_everything_goes_up_again(self):
        self.upload()
        for junk in ("{not json", "[1, 2]", '"text"'):
            write(os.path.join(self.a.MAPS, ".uploaded-world.json"), junk.encode())
            self.gcs.requests.clear()
            self.assertTrue(self.upload())
            self.assertEqual(self.gcs.keys(), self.all, junk)

    def test_links_odd_names_and_oversize_files_stay_behind(self):
        secret = os.path.join(self.tmp.name, "secret")
        write(secret, b"the server's secrets")
        os.symlink(secret, os.path.join(self.out, "over", "0", "9_9.png"))       # a link with a tile's name
        os.remove(os.path.join(self.out, "markers.json"))
        os.symlink(secret, os.path.join(self.out, "markers.json"))
        self.tile("over/0/8_8.png", bytes(self.a.MAP_FILE_MAX + 1))               # larger than a tile can be
        self.tile("over/0/7_7.png", b"")                                          # nothing in it
        self.tile("over/0/..png")
        self.tile("over/0/0_0.png.tmp")
        self.tile("over/0/notes.txt")
        os.makedirs(os.path.join(self.out, "over", "0", "6_6.png"))               # a folder with a tile's name
        self.assertTrue(self.upload())
        self.assertEqual(self.gcs.keys(), ["maptiles/world/over/0/0_0.png", "maptiles/world/over/1/0_0.png",
                                           "maptiles/world/nether/0/-1_-1.png", "maptiles/world/map.json"])
        for r in self.gcs.requests:
            self.assertNotIn(b"secrets", r["body"])

    def test_the_policys_own_size_limit_counts_too(self):
        self.policy["png"]["max_bytes"] = 9
        self.assertTrue(self.upload())
        self.assertEqual(self.gcs.keys(), ["maptiles/world/over/0/0_0.png", "maptiles/world/over/1/0_0.png",
                                           "maptiles/world/markers.json", "maptiles/world/map.json"])   # not the 10-byte tile

    def test_each_kind_has_its_own_size_limit(self):
        self.policy["json"]["max_bytes"] = 9                          # markers.json is 7 bytes, map.json 17
        self.assertTrue(self.upload())
        self.assertEqual(self.gcs.keys(), self.all[:4])               # every tile (the PNG limit is its own), no index
        self.gcs.requests.clear()
        self.policy["json"]["max_bytes"], self.policy["png"]["max_bytes"] = 1_000_000, 1
        self.tile("over/0/5_5.png", b"another tile")
        self.assertTrue(self.upload())
        self.assertEqual(self.gcs.keys(), ["maptiles/world/map.json"])

    def test_a_refusal_stops_the_run(self):
        for status in (403, 400, 500, 301, 404):
            with self.subTest(status=status):
                self.gcs = FakeStorage([204, status])
                try:
                    os.remove(os.path.join(self.a.MAPS, ".uploaded-world.json"))
                except OSError:
                    pass
                self.assertFalse(self.upload())
                self.assertEqual(len(self.gcs.requests), 2)          # nothing after the refusal: map.json did not go up
                self.assertEqual(self.record(), {"over/0/0_0.png": zlib.crc32(b"tile one")})
                self.assertIn(f"map upload refused (HTTP {status})", self.logs)
                self.assertEqual(self.gcs.closed, 1)
                self.gcs = FakeStorage()                              # the next run carries on from there
                self.assertTrue(self.upload())
                self.assertEqual(self.gcs.keys(), self.all[1:])

    def test_other_success_codes_count(self):
        self.gcs = FakeStorage([200, 201, 204])
        self.assertTrue(self.upload())
        self.assertEqual(len(self.gcs.requests), 5)

    def test_the_stop_event_aborts(self):
        self.stop.set()
        self.assertFalse(self.upload())
        self.assertEqual((self.gcs.requests, self.gcs.opened), ([], 0))

    def test_the_stop_event_aborts_between_files(self):
        self.gcs.before = lambda: len(self.gcs.requests) == 1 and self.stop.set()   # during the second upload
        self.assertFalse(self.upload())
        self.assertEqual(self.gcs.keys(), self.all[:2])
        self.assertEqual(sorted(self.record()), ["over/0/0_0.png", "over/1/0_0.png"])

    def test_the_time_limit(self):
        self.assertFalse(self.upload(seconds=-1))                    # no time at all
        self.assertEqual(self.gcs.requests, [])
        self.assertIn("map: uploaded 0 file(s); the rest goes up next time", self.logs)
        clock = iter([100.0, 100.0, 100.0, 500.0, 500.0, 500.0, 500.0])   # the limit passes after two files
        with mock.patch.object(self.a.time, "monotonic", lambda: next(clock)):
            self.assertFalse(self.upload(seconds=240))
        self.assertEqual(self.gcs.keys(), self.all[:2])
        self.assertTrue(self.upload())
        self.assertEqual(self.gcs.keys(), self.all)

    def test_a_dropped_connection_is_tried_once_more(self):
        self.gcs = FakeStorage([204, ConnectionResetError("gone")])
        self.assertTrue(self.upload())
        self.assertEqual(self.gcs.keys(), self.all)
        self.assertEqual(self.gcs.opened, 2)                          # on a new connection
        self.gcs = FakeStorage([OSError("down"), OSError("still down")])
        self.tile("over/0/0_0.png", b"changed")
        self.assertFalse(self.upload())                               # twice in a row: give up for now
        self.assertEqual(self.gcs.requests, [])
        self.assertIn("map upload refused (HTTP None)", self.logs)

    def test_no_connection_at_all(self):
        def refuse():
            raise OSError("no route")
        self.assertFalse(self.a.upload_map("world", self.policy, self.out, self.stop, connect=refuse))
        self.assertFalse(os.path.exists(os.path.join(self.a.MAPS, ".uploaded-world.json.tmp")))
        self.assertEqual(self.record(), {})

    def test_the_default_connection_is_cloud_storage_only(self):
        made = []

        class Conn(FakeStorage):
            def __init__(self, host, timeout=None):
                super().__init__()
                made.append((host, timeout))
        with mock.patch.object(self.a.http.client, "HTTPSConnection", Conn):
            self.assertTrue(self.a.upload_map("world", self.policy, self.out, self.stop))
        self.assertEqual(made, [("storage.googleapis.com", 60)])


class FakeProc:
    def __init__(self, code=0, out='over: 2 tiles\n{"drawn": 4, "left": 0}\n', running=False):
        self.returncode, self.stdout, self.running, self.killed = code, io.StringIO(out), running, False

    def poll(self):
        return None if self.running else self.returncode

    def wait(self, timeout=None):
        self.running = False
        return self.returncode

    def kill(self):
        self.killed = True


class Draw(MapCase):
    """draw_map: mc-map runs in a container that can reach nothing and write to one folder."""

    def setUp(self):
        super().setUp()
        write(os.path.join(self.a.DATA, "world", "level.dat"))
        os.makedirs(os.path.join(self.a.DATA, "world_nether"))
        self.cmds, self.popen = [], []
        self.a.map_image = lambda build=True: "mc-map:0123456789abcdef"

        class R:
            returncode, stdout, stderr = 0, "", ""
        self.a.run = lambda args, timeout=120: self.cmds.append(args) or R()
        self.proc = FakeProc()

        def popen(args, **kw):
            self.popen.append((args, kw))
            return self.proc
        patch = mock.patch.object(self.a.subprocess, "Popen", popen)
        patch.start()
        self.addCleanup(patch.stop)
        self.stop = threading.Event()

    def test_the_container_is_shut_in(self):
        self.assertTrue(self.a.draw_map("world", self.out, self.stop, seconds=99))
        (args, kw), = self.popen
        self.assertEqual(args[:2], ["docker", "run"])
        self.assertNotIn("shell", kw)                                # an argument list, no shell
        for flags in (["--network", "none"], ["--read-only"], ["--cap-drop", "ALL"],
                      ["--security-opt", "no-new-privileges"], ["--rm"], ["--name", "mc-map"]):
            self.assertIn(" ".join(flags), " ".join(args))
        self.assertNotIn("--privileged", args)
        user = args[args.index("--user") + 1]
        self.assertRegex(user, r"^[1-9][0-9]*:[0-9]+\Z")             # never root
        mounts = [args[i + 1] for i, a in enumerate(args) if a == "-v"]
        data = os.path.realpath(self.a.DATA)
        self.assertEqual([m for m in mounts if not m.endswith(":ro")], [f"{self.out}:/out"])   # one place to write
        self.assertEqual(sorted(os.path.realpath(m.split(":")[0]) for m in mounts if ":/data/" in m),
                         [os.path.join(data, "world"), os.path.join(data, "world_nether")])    # this world only
        self.assertIn(f"{self.a.MAP_SCRIPT}:/mc-map.py:ro", mounts)
        tail = args[args.index("mc-map:0123456789abcdef"):]
        self.assertEqual(tail, ["mc-map:0123456789abcdef", "python", "-I", "/mc-map.py", "render", "--data", "/data",
                                "--world", "world", "--out", "/out", "--seconds", "99"])
        self.assertIn(["docker", "rm", "-f", "mc-map"], self.cmds)   # a leftover from before is cleared first
        self.assertTrue(any("mc-map exit 0" in line and "drawn" in line for line in self.logs))

    def test_usercache_is_lent_read_only_for_the_names_on_beds(self):
        mounts = lambda: [a for i, a in enumerate(self.popen[-1][0]) if i and self.popen[-1][0][i - 1] == "-v"]
        self.assertTrue(self.a.draw_map("world", self.out, self.stop))
        self.assertFalse(any("usercache" in m for m in mounts()))          # none on this server: nothing lent
        cache = os.path.join(self.a.DATA, "usercache.json")
        write(cache, b"[]")
        self.assertTrue(self.a.draw_map("world", self.out, self.stop))
        self.assertIn(f"{cache}:/data/usercache.json:ro", mounts())         # the one file, read-only
        os.remove(cache)
        os.symlink(os.path.join(self.a.DATA, "world", "level.dat"), cache)
        self.assertTrue(self.a.draw_map("world", self.out, self.stop))
        self.assertFalse(any("usercache" in m for m in mounts()))          # a link is not followed

    def test_the_full_pass_has_three_gigabytes_and_no_live_rules(self):
        self.a._live["near"] = [("over", 10, -20)]                   # where the players were: not the full pass's business
        self.assertTrue(self.a.draw_map("world", self.out, self.stop))
        args = self.popen[0][0]
        self.assertEqual(args[args.index("--memory") + 1], "3g")
        self.assertEqual(args.count("--memory"), 1)
        for flag in ("--live", "--near", "--settle", "--regions", "--max-bytes", "--cpus", "--cpu-shares", "--memory-swap"):
            self.assertNotIn(flag, args, flag)
        self.assertEqual(args[args.index("--seconds") + 1], str(self.a.MAP_DRAW_SECONDS))

    def test_a_live_pass_is_held_small_beside_the_game(self):
        self.assertTrue(self.a.draw_map("world", self.out, self.stop, self.a.MAP_LIVE_SECONDS, live=True))
        (args, kw), = self.popen
        line = " ".join(args)
        self.assertIn("--memory 384m --memory-swap 384m --oom-score-adj 1000 --cpus 0.5 --cpu-shares 2", line)
        self.assertNotIn("--memory 3g", line)
        self.assertEqual((args.count("--memory"), args.count("--cpus")), (1, 1))
        # ... and shut in exactly as the full pass is.
        for flags in (["--network", "none"], ["--read-only"], ["--cap-drop", "ALL"], ["--security-opt", "no-new-privileges"],
                      ["--rm"], ["--name", "mc-map"], ["--pids-limit", "64"], ["--tmpfs", "/tmp:size=16m"]):
            self.assertIn(" ".join(flags), line)
        self.assertNotIn("--privileged", args)
        self.assertRegex(args[args.index("--user") + 1], r"^[1-9][0-9]*:[0-9]+\Z")
        mounts = [args[i + 1] for i, a in enumerate(args) if a == "-v"]
        self.assertEqual([m for m in mounts if not m.endswith(":ro")], [f"{self.out}:/out"])
        self.assertTrue(all(m.endswith(":ro") for m in mounts if ":/data/" in m))     # the world is only ever read
        tail = args[args.index("mc-map:0123456789abcdef"):]
        self.assertEqual(tail, ["mc-map:0123456789abcdef", "python", "-I", "/mc-map.py", "render", "--data", "/data",
                                "--world", "world", "--out", "/out", "--seconds", "45",
                                "--live", "--settle", "0", "--regions", "24", "--max-bytes", "64000000",
                                "--pass-bytes", "256000000"])
        self.assertLess(args.index("--cpu-shares"), args.index("mc-map:0123456789abcdef"))   # docker's flags, not mc-map's
        self.assertNotIn("shell", kw)

    def test_the_live_numbers(self):
        a = self.a
        self.assertEqual((a.MAP_LIVE_SECONDS, a.MAP_LIVE_UPLOAD_SECONDS, a.MAP_LIVE_REGIONS, a.MAP_LIVE_SETTLE), (45, 60, 24, 0))   # (review of #60) no wait: see test_map.Live
        self.assertEqual((a.MAP_LIVE_REGION_BYTES, a.MAP_LIVE_CPUS, a.MAP_LIVE_MEMORY), (64_000_000, "0.5", "384m"))
        self.assertEqual((a.MAP_LIVE_FREE, a.MAP_LIVE_PASS_BYTES), (512_000_000, 256_000_000))
        self.assertGreater(a.MAP_LIVE_FREE, 384_000_000)                 # more than a pass may ever use
        self.assertEqual((a.MAP_LIVE_FILES, a.MAP_LIVE_BYTES), (20000, 1_000_000_000))
        self.assertEqual((a.MAP_LAG_SECONDS, a.MAP_LAG_WORDS, a.MAP_LIVE_KEY), (600, "Can't keep up!", "mc-map-live"))
        self.assertLess(a.MAP_LIVE_SECONDS + 30 + a.MAP_LIVE_UPLOAD_SECONDS, 120 + 60)   # a pass is over well inside the shortest interval

    def test_a_live_pass_is_told_where_the_players_are(self):
        self.a._live["near"] = [("over", 10, -20), ("nether", 1, 2), ("moon", 5, 5), ("end", -7, 0), ("over", 1.9, -2.5)]
        self.assertTrue(self.a.draw_map("world", self.out, self.stop, 45, live=True))
        args = self.popen[0][0]
        self.assertEqual(args[-2:], ["--near", "over:10:-20;nether:1:2;end:-7:0;over:1:-2"])   # one argument, three known places
        self.assertRegex(args[-1], r"^[a-z0-9:;-]+\Z")
        self.popen.clear()
        for near in ([], [("moon", 1, 2)]):                          # nobody to go by: no such argument at all
            self.a._live["near"], self.proc = near, FakeProc()
            self.assertTrue(self.a.draw_map("world", self.out, self.stop, 45, live=True))
            self.assertNotIn("--near", self.popen.pop()[0])

    def test_a_live_pass_that_never_ends_is_killed_thirty_seconds_after_its_time(self):
        for live, seconds, limit in ((True, 45, 75), (False, 45, 165), (False, 600, 720)):
            self.proc, self.cmds[:] = FakeProc(running=True), []
            clock, naps = iter([0.0, float(limit), limit + 0.5]), []
            with mock.patch.object(self.a.time, "monotonic", lambda: next(clock)), \
                    mock.patch.object(self.a.time, "sleep", naps.append):
                self.assertFalse(self.a.draw_map("world", self.out, self.stop, seconds, live=live))
            self.assertEqual(naps, [1], (live, seconds))              # at the limit itself it still ran; a moment later: ended
            self.assertEqual(self.cmds[-1], ["docker", "kill", "mc-map"])
            self.assertFalse(self.proc.running)

    def test_a_live_pass_with_nothing_new_says_nothing(self):
        self.proc = FakeProc(out='over: 2 tiles\n{"drawn": 0, "left": 0, "torn": 0, "read": 0}\n')
        self.assertTrue(self.a.draw_map("world", self.out, self.stop, 45, live=True))
        self.assertEqual(self.logs, [])
        self.proc = FakeProc(out='over: 2 tiles\n{"drawn": 3, "left": 0, "torn": 0, "read": 3}\n')
        self.assertTrue(self.a.draw_map("world", self.out, self.stop, 45, live=True))
        self.assertEqual(len(self.logs), 1)
        self.assertIn('mc-map exit 0: {"drawn": 3', self.logs[0])
        self.logs.clear()
        self.proc = FakeProc(code=1, out='{"drawn": 0}\n')            # a pass that failed is said, whatever it printed
        self.assertFalse(self.a.draw_map("world", self.out, self.stop, 45, live=True))
        self.assertEqual(len(self.logs), 1)
        self.logs.clear()
        self.proc = FakeProc(out='{"drawn": 0, "left": 0}\n')         # the full pass always says how it went
        self.assertTrue(self.a.draw_map("world", self.out, self.stop))
        self.assertEqual(len(self.logs), 1)

    def test_a_failed_run_is_not_a_drawn_map(self):
        self.proc = FakeProc(code=1, out="Traceback\nValueError: \x1b[31mboom\x1b[0m\n")
        self.assertFalse(self.a.draw_map("world", self.out, self.stop))
        self.assertFalse(any("\x1b" in line for line in self.logs))   # its last line is cleaned before it is logged

    def test_stop_kills_the_container(self):
        self.proc = FakeProc(running=True)
        with mock.patch.object(self.a.time, "sleep", lambda s: self.stop.set()):   # asked to stop while it draws
            self.assertFalse(self.a.draw_map("world", self.out, self.stop))
        self.assertEqual(self.cmds[-1], ["docker", "kill", "mc-map"])
        self.assertFalse(self.proc.running)

    def test_a_run_that_never_ends_is_killed(self):
        self.proc = FakeProc(running=True)
        clock = iter([0.0] + [10_000.0] * 5)
        with mock.patch.object(self.a.time, "monotonic", lambda: next(clock)):
            self.assertFalse(self.a.draw_map("world", self.out, self.stop, seconds=60))
        self.assertEqual(self.cmds[-1], ["docker", "kill", "mc-map"])

    def test_stopped_before_it_starts(self):
        self.stop.set()
        self.assertFalse(self.a.draw_map("world", self.out, self.stop))
        self.assertEqual(self.popen, [])

    def test_nothing_runs_without_an_image_or_a_world(self):
        self.a.map_image = lambda build=True: None
        self.assertFalse(self.a.draw_map("world", self.out, self.stop))
        self.a.map_image = lambda build=True: "mc-map:0123456789abcdef"
        self.assertFalse(self.a.draw_map("nosuchworld", os.path.join(self.a.MAPS, "nosuchworld"), self.stop))
        self.assertEqual(self.popen, [])

    def test_a_symlinked_output_folder_is_refused(self):
        elsewhere = os.path.join(self.tmp.name, "elsewhere")
        os.makedirs(elsewhere)
        os.rmdir(self.out)
        os.symlink(elsewhere, self.out)
        self.assertFalse(self.a.draw_map("world", self.out, self.stop))
        self.assertEqual(self.popen, [])

    def test_a_symlinked_dimension_folder_is_not_mounted(self):
        os.rmdir(os.path.join(self.a.DATA, "world_nether"))
        os.symlink(self.tmp.name, os.path.join(self.a.DATA, "world_nether"))
        self.assertTrue(self.a.draw_map("world", self.out, self.stop))
        mounts = [a for a in self.popen[0][0] if ":/data/" in a]
        self.assertEqual(len(mounts), 1)
        self.assertTrue(mounts[0].endswith("/world:/data/world:ro"))


class Image(MapCase):
    def setUp(self):
        super().setUp()
        self.a.MAP_BUILD = os.path.join(self.tmp.name, "build")
        write(os.path.join(self.a.MAP_BUILD, "Dockerfile"), b"FROM scratch\n")
        write(os.path.join(self.a.MAP_BUILD, "requirements.txt"), b"numpy==0\n")
        self.cmds, self.codes = [], {}

        class R:
            def __init__(self, code):
                self.returncode, self.stdout, self.stderr = code, "", ""
        self.a.run = lambda args, timeout=120: self.cmds.append(args) or R(self.codes.get(args[1], 0))

    def test_an_image_that_is_there_is_not_built_again(self):
        tag = self.a.map_image()
        self.assertRegex(tag, r"^mc-map:[0-9a-f]{16}\Z")
        self.assertEqual([c[:3] for c in self.cmds], [["docker", "image", "inspect"]])

    def test_a_changed_dockerfile_is_a_new_image(self):
        first = self.a.map_image()
        write(os.path.join(self.a.MAP_BUILD, "requirements.txt"), b"numpy==1\n")
        self.codes["image"] = 1                                      # not built yet
        second = self.a.map_image()
        self.assertNotEqual(first, second)
        self.assertEqual(self.cmds[-1], ["docker", "build", "-q", "-t", second, self.a.MAP_BUILD])

    def test_a_failed_build(self):
        self.codes.update(image=1, build=1)
        self.assertIsNone(self.a.map_image())

    def test_asked_not_to_build_it_does_not(self):
        # (review) A live pass never builds the image beside the game.
        tag = self.a.map_image(build=False)
        self.assertRegex(tag, r"^mc-map:[0-9a-f]{16}\Z")
        self.codes["image"] = 1
        self.cmds.clear()
        self.assertIsNone(self.a.map_image(build=False))
        self.assertEqual([c[:3] for c in self.cmds], [["docker", "image", "inspect"]])
        self.assertEqual(self.logs, [])

    def test_the_startup_script_builds_it_before_the_server_starts(self):
        ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(ROOT, "scripts", "startup.sh.tftpl")) as f:
            src = f.read()
        build = "timeout 240 /usr/bin/python3 -I /usr/local/sbin/mc-agent map-image || true\n"
        self.assertEqual(src.count(build), 1)
        self.assertLess(src.index('compose.yml" pull'), src.index(build))
        self.assertLess(src.index(build), src.index('compose.yml" up -d'))
        with open(os.path.join(ROOT, "scripts", "mc-agent.py")) as f:
            self.assertIn('elif mode == "map-image":', f.read())


class RunMap(MapCase):
    """The map thread: draw, then upload, and always an end state."""

    def setUp(self):
        super().setUp()
        write(os.path.join(self.a.DATA, "world", "level.dat"))
        self.states, self.calls = [], []
        self.a.report_again = lambda: self.states.append(self.a._map["state"])
        self.drawn, self.uploaded = True, True
        self.stop = threading.Event()

        def draw(world, out, stop):
            self.calls.append(("draw", world, out))
            if isinstance(self.drawn, Exception):
                raise self.drawn
            return self.drawn

        def upload(world, policy, out, stop):
            self.calls.append(("upload", world, policy["bucket"], out))
            return self.uploaded
        self.a.draw_map, self.a.upload_map = draw, upload
        write(self.a.BUSY)

    def test_drawn_and_uploaded(self):
        self.a.run_map("world", self.policy, self.stop)
        self.assertEqual(self.states, ["drawing", "uploading", "done"])
        self.assertEqual(self.calls, [("draw", "world", self.out), ("upload", "world", "test-project-mc-maps", self.out)])
        self.assertFalse(os.path.exists(self.a.BUSY))                # the VM may switch itself off now
        self.assertEqual(self.a._map["state"], "done")
        self.assertLessEqual(abs(self.a._map["at"] - time.time()), 5)

    def test_without_a_policy_it_is_drawn_and_kept(self):
        self.a.run_map("world", None, self.stop)
        self.assertEqual(self.states, ["drawing", "kept"])
        self.assertEqual([c[0] for c in self.calls], ["draw"])       # no upload
        self.assertFalse(os.path.exists(self.a.BUSY))

    def test_a_policy_for_another_world_is_drawn_and_kept(self):
        other = self.a.parse_map_policy(json.dumps(policy_doc("two")), NOW)
        self.assertIsNotNone(other)
        self.a.run_map("world", other, self.stop)
        self.assertEqual(self.states, ["drawing", "kept"])            # never "uploading"
        self.assertEqual(self.calls, [("draw", "world", self.out)])   # no upload
        self.assertFalse(os.path.exists(self.a.BUSY))
        self.assertIn("map of world: kept", self.logs)

    def test_an_upload_that_did_not_finish_is_kept(self):
        self.uploaded = False
        self.a.run_map("world", self.policy, self.stop)
        self.assertEqual(self.states, ["drawing", "uploading", "kept"])

    def test_a_failed_draw_is_not_uploaded(self):
        for drawn in (False, RuntimeError("docker fell over"), OSError("disk")):
            self.states, self.calls, self.drawn = [], [], drawn
            write(self.a.BUSY)
            self.a.run_map("world", self.policy, self.stop)          # and it doesn't raise
            self.assertEqual(self.states, ["drawing", "failed"])
            self.assertEqual([c[0] for c in self.calls], ["draw"])
            self.assertFalse(os.path.exists(self.a.BUSY))

    def test_stopped_leaves_the_busy_file_to_whoever_stopped_it(self):
        self.a.draw_map = lambda world, out, stop: stop.set() or False
        self.a.run_map("world", self.policy, self.stop)
        self.assertEqual(self.states, ["drawing", "stopped"])
        self.assertTrue(os.path.exists(self.a.BUSY))
        self.assertEqual([c[0] for c in self.calls], [])

    def test_stopped_while_uploading(self):
        self.a.upload_map = lambda world, policy, out, stop: stop.set() or False
        self.a.run_map("world", self.policy, self.stop)
        self.assertEqual(self.states, ["drawing", "uploading", "stopped"])

    def test_not_a_world(self):
        os.makedirs(os.path.join(self.a.DATA, "mods"))               # a folder, but no level.dat
        os.symlink(os.path.join(self.a.DATA, "world"), os.path.join(self.a.DATA, "linked"))
        for world in ("mods", "linked", "missing", "../world", "World", ""):
            self.states, self.calls = [], []
            write(self.a.BUSY)
            self.a.run_map(world, self.policy, self.stop)
            self.assertEqual((self.states, self.calls), (["failed"], []), world)
            self.assertFalse(os.path.exists(self.a.BUSY))

    def test_every_state_is_one_the_page_knows(self):
        for drawn, uploaded, policy in ((True, True, self.policy), (True, False, self.policy), (False, True, self.policy),
                                        (True, True, None)):
            self.drawn, self.uploaded = drawn, uploaded
            self.a.run_map("world", policy, self.stop)
        self.assertTrue(set(self.states) <= set(self.a.MAP_STATES), self.states)

    def test_a_world_switch_keeps_the_busy_file(self):
        self.a._switching = True
        self.a.run_map("world", self.policy, self.stop)
        self.assertEqual(self.states[-1], "done")
        self.assertTrue(os.path.exists(self.a.BUSY))


class RunMapAndUpload(MapCase):
    """run_map with the real upload_map behind it; only the drawing and the connection are stand-ins."""

    def test_a_policy_for_another_world_reaches_no_storage(self):
        write(os.path.join(self.a.DATA, "world", "level.dat"))
        self.tile("over/0/0_0.png", b"tile")
        self.tile("map.json", b"{}")
        self.a.report_again = lambda: None
        self.a.draw_map = lambda world, out, stop: True
        stop, opened = threading.Event(), []
        with mock.patch.object(self.a.http.client, "HTTPSConnection", lambda *a, **k: opened.append(a) or FakeStorage()):
            self.a.run_map("world", self.a.parse_map_policy(json.dumps(policy_doc("two")), NOW), stop)
            self.assertEqual((self.a._map["state"], opened), ("kept", []))
            self.assertFalse(os.path.exists(os.path.join(self.a.MAPS, ".uploaded-world.json")))
            self.a.run_map("world", self.policy, stop)                # its own: it goes up
        self.assertEqual((self.a._map["state"], len(opened)), ("done", 1))


class StepCase(MapCase):
    """map_step with docker, the map job and the server's start all stand-ins."""

    def setUp(self):
        super().setUp()
        write(self.a.ARMED)
        self.status = "running"
        self.a.container_status = lambda: self.status
        self.jobs, self.cmds, self.composed, self.boots = [], [], [], []
        self.release = threading.Event()                             # lets the stand-in job finish by itself
        self.started = threading.Semaphore(0)

        def job(world, policy, stop):
            self.jobs.append((world, policy, stop))
            self.started.release()
            while not stop.is_set() and not self.release.is_set():
                stop.wait(0.01)
        self.real_run_map = self.a.run_map
        self.a.run_map = job
        self.a.run = lambda args, timeout=120: self.cmds.append(args)
        self.a.compose = lambda *args, timeout=300: self.composed.append(args)
        self.a.boot_restart = lambda world, kind, since: self.boots.append((world, kind))
        self.applied = {"rev": 1, "world": "world", "players": []}
        self.attrs = {"mc-map": json.dumps(policy_doc())}
        self.addCleanup(self.finish)

    def finish(self):
        self.release.set()
        th = self.a._mapjob["thread"]
        if th:
            th.join(5)

    def step(self, now=NOW, **attrs):
        return self.a.map_step(self.applied, dict(self.attrs, **attrs), now)

    def wake(self, at):
        return {"mc-wake": json.dumps({"v": 1, "at": at})}

    def running(self):
        """Wait until the job thread that was just started is really running."""
        self.assertTrue(self.started.acquire(timeout=10))

    def start_job(self):
        self.status = "exited"
        self.assertFalse(self.step(NOW))
        self.assertTrue(self.step(NOW + 20))
        self.running()
        self.assertEqual(len(self.jobs), 1)


class Step(StepCase):
    """map_step: what the main loop does about the map, one look at a time."""

    def test_nothing_happens_while_the_server_runs(self):
        for _ in range(3):
            self.assertFalse(self.step())
        self.assertEqual((self.jobs, self.cmds), ([], []))
        self.assertFalse(os.path.exists(self.a.BUSY))
        self.assertFalse(self.a._mapjob["down_told"])

    def test_the_job_starts_at_the_second_look_at_a_stopped_server(self):
        self.status = "exited"
        self.assertFalse(self.step(NOW))                             # might be docker restarting it: wait a look
        self.assertEqual(self.jobs, [])
        self.assertFalse(os.path.exists(self.a.BUSY))
        self.assertTrue(self.step(NOW + 20))                         # True: report now
        self.running()
        world, policy, stop = self.jobs[0]
        self.assertEqual((world, policy), ("world", self.policy))
        self.assertFalse(stop.is_set())
        self.assertTrue(os.path.exists(self.a.BUSY))                 # holds the VM on
        self.assertTrue(self.a._mapjob["down_told"])
        self.assertEqual(self.a._mapjob["thread"].name, "map")
        self.assertTrue(self.a._mapjob["thread"].daemon)

    def test_down_and_map_are_in_the_report(self):
        sent = []
        self.a.put_guest = lambda key, value, timeout=10: sent.append((key, value)) or True
        self.a.report(self.applied)
        self.assertEqual((sent[-1][0], sent[-1][1]["down"]), ("state", False))
        self.assertNotIn("map", sent[-1][1])
        self.start_job()
        self.a._map.update(state="drawing", at=NOW)
        self.a.report(self.applied)
        self.assertIs(sent[-1][1]["down"], True)
        self.assertEqual(sent[-1][1]["map"], {"state": "drawing", "at": NOW})
        json.dumps(sent[-1][1])

    def test_the_job_is_kept_alive_and_runs_once(self):
        self.start_job()
        os.remove(self.a.BUSY)
        self.assertFalse(self.step(NOW + 40))
        self.assertTrue(os.path.exists(self.a.BUSY))                 # freshened while the job runs
        self.release.set()
        self.a._mapjob["thread"].join(5)
        os.remove(self.a.BUSY)
        for i in range(3):
            self.assertFalse(self.step(NOW + 60 + i))
        self.assertEqual(len(self.jobs), 1)                          # not again for the same stop
        self.assertFalse(os.path.exists(self.a.BUSY))                # and nothing holds the VM on any more
        self.assertTrue(self.a._mapjob["down_told"])                 # still "down" for the page

    def test_a_job_that_takes_too_long_is_told_to_stop(self):
        """Out of time: the job is told to stop AND the VM is let go at that same look. The job
        here is the real run_map, which leaves the busy file alone once it has been told to stop,
        and this test never removes that file itself: only map_step can."""
        write(os.path.join(self.a.DATA, "world", "level.dat"))
        states = []
        self.a.report_again = lambda: states.append(self.a._map["state"])

        def draw(world, out, stop):                                   # a draw that is slow to die after being told
            self.started.release()
            self.release.wait(30)
            return False
        self.a.draw_map, self.a.run_map = draw, self.real_run_map
        self.status = "exited"
        self.assertFalse(self.step(NOW))
        self.assertTrue(self.step(NOW + 20))
        self.running()
        th, stop = self.a._mapjob["thread"], self.a._mapjob["stop"]
        self.assertTrue(os.path.exists(self.a.BUSY))
        self.assertFalse(self.step(NOW + 20 + self.a.MAP_TOTAL - 1))
        self.assertFalse(stop.is_set())
        self.assertTrue(os.path.exists(self.a.BUSY))                 # held on right up to the limit
        self.assertFalse(self.step(NOW + 20 + self.a.MAP_TOTAL))
        self.assertTrue(stop.is_set())
        self.assertFalse(os.path.exists(self.a.BUSY))                # let go by map_step itself, at once
        for later in (20, 40, 600, 3600):                            # and not taken up again while the job lingers
            self.assertFalse(self.step(NOW + 20 + self.a.MAP_TOTAL + later))
            self.assertTrue(th.is_alive())
            self.assertFalse(os.path.exists(self.a.BUSY), later)
        self.release.set()
        th.join(5)
        self.assertFalse(th.is_alive())
        self.assertEqual(states, ["drawing", "stopped"])
        self.assertFalse(os.path.exists(self.a.BUSY))                # the job's own ending didn't put it back
        for later in (4000, 4020):
            self.assertFalse(self.step(NOW + 20 + self.a.MAP_TOTAL + later))
            self.assertFalse(os.path.exists(self.a.BUSY))
        self.assertIs(self.a._mapjob["thread"], th)                  # and no second job for the same stop

    def test_a_job_that_ends_in_time_lets_go_by_itself(self):
        """The other half: not told to stop, the real run_map removes the busy file when it ends."""
        write(os.path.join(self.a.DATA, "world", "level.dat"))
        self.a.report_again = lambda: None

        def draw(world, out, stop):
            self.started.release()
            self.release.wait(30)
            return True
        self.a.draw_map, self.a.run_map = draw, self.real_run_map
        self.attrs = {}                                               # no policy: drawn and kept
        self.status = "exited"
        self.assertFalse(self.step(NOW))
        self.assertTrue(self.step(NOW + 20))
        self.running()
        self.assertFalse(self.step(NOW + 40))
        self.assertTrue(os.path.exists(self.a.BUSY))
        self.release.set()
        self.a._mapjob["thread"].join(5)
        self.assertEqual(self.a._map["state"], "kept")
        self.assertFalse(self.a._mapjob["stop"].is_set())
        self.assertFalse(os.path.exists(self.a.BUSY))
        self.assertFalse(self.step(NOW + 60))
        self.assertFalse(os.path.exists(self.a.BUSY))

    def test_the_limit_is_thirteen_minutes(self):
        self.assertEqual(self.a.MAP_TOTAL, 780)

    def test_without_a_policy_the_job_still_runs(self):
        for raw in (None, "", "garbage", json.dumps(policy_doc(exp=NOW - 5)), json.dumps(policy_doc(prefix="exports/")),
                    json.dumps(policy_doc(prefix="maptiles/")), json.dumps(old_policy_doc())):
            with self.subTest(raw=raw):
                self.a._mapjob.update(thread=None, stop=None, began=0.0, down=0.0, down_told=False, done=False)
                self.jobs.clear()
                self.release.clear()
                self.status = "exited"
                attrs = {} if raw is None else {"mc-map": raw}
                self.assertFalse(self.a.map_step(self.applied, attrs, NOW))
                self.assertTrue(self.a.map_step(self.applied, attrs, NOW + 20))
                self.running()
                self.assertEqual(self.jobs[0][:2], ("world", None))  # run_map draws, and keeps it for later
                self.finish()

    def test_the_server_coming_back_clears_down(self):
        self.start_job()
        self.finish()
        self.status = "running"
        self.assertTrue(self.step(NOW + 100))                        # the page was told "down": tell it otherwise
        self.assertFalse(self.a._mapjob["down_told"])
        self.assertFalse(self.step(NOW + 120))
        self.status = "exited"                                       # and the next stop gets a map of its own
        self.release.clear()
        self.assertFalse(self.step(NOW + 140))
        self.assertTrue(self.step(NOW + 160))
        self.running()
        self.assertEqual(len(self.jobs), 2)

    def test_a_restart_in_between_is_not_a_stop(self):
        self.status = "exited"
        self.assertFalse(self.step(NOW))
        self.status = "running"
        self.assertFalse(self.step(NOW + 20))                        # nothing was told, so nothing to take back
        self.status = "exited"
        self.assertFalse(self.step(NOW + 40))
        self.assertEqual(self.jobs, [])

    def test_not_before_the_startup_script_has_finished(self):
        os.remove(self.a.ARMED)
        self.status = "exited"
        for i in range(3):
            self.assertFalse(self.step(NOW + i))
        self.assertEqual(self.jobs, [])

    def test_not_during_a_world_switch(self):
        self.a._switching = True
        self.status = "exited"
        for i in range(3):
            self.assertFalse(self.step(NOW + i, **self.wake(NOW + i)))
        self.assertEqual((self.jobs, self.composed), ([], []))

    def test_not_when_docker_does_not_answer_or_says_something_else(self):
        for status in (None, "", "created", "restarting", "paused", "dead", "removing"):
            self.status = status
            for i in range(3):
                self.assertFalse(self.step(NOW + i))
        self.assertEqual(self.jobs, [])

    def test_a_fresh_wake_kills_the_job_and_starts_the_server(self):
        self.status = "exited"
        self.assertFalse(self.step(NOW, **self.wake(NOW - 5000)))    # the first look only notes what is there
        self.assertTrue(self.step(NOW + 20, **self.wake(NOW - 5000)))
        self.running()
        stop, thread = self.jobs[0][2], self.a._mapjob["thread"]
        self.assertTrue(thread.is_alive())
        self.assertTrue(self.step(NOW + 40, **self.wake(NOW + 38)))  # Start was pressed two seconds ago
        self.assertTrue(stop.is_set())
        self.assertFalse(thread.is_alive())
        self.assertEqual(self.cmds, [["docker", "kill", "mc-map"]])
        self.assertEqual(self.composed, [("up", "-d")])
        self.assertEqual(self.boots, [("world", "load")])
        self.assertFalse(os.path.exists(self.a.BUSY))
        self.assertFalse(self.a._mapjob["down_told"])
        self.assertEqual(len(self.jobs), 1)
        self.status = "running"
        self.assertFalse(self.step(NOW + 60, **self.wake(NOW + 38)))
        self.assertEqual(self.composed, [("up", "-d")])              # once

    def test_a_wake_before_the_job_has_started(self):
        self.status = "exited"
        self.assertFalse(self.step(NOW))
        self.assertTrue(self.step(NOW + 20, **self.wake(NOW + 19)))
        self.assertEqual((self.jobs, self.composed, self.cmds), ([], [("up", "-d")], []))   # no job to kill

    def test_a_wake_from_a_clock_a_little_ahead_still_counts(self):
        # The page stamps the request with its own clock, which may run ahead of the VM's.
        self.status = "exited"
        self.assertFalse(self.step(NOW))
        self.assertTrue(self.step(NOW + 20, **self.wake(NOW + 80)))
        self.assertEqual(self.composed, [("up", "-d")])

    def test_a_wake_far_in_the_future_is_ignored(self):
        self.status = "exited"
        self.assertFalse(self.step(NOW))
        self.step(NOW + 20, **self.wake(NOW + 5000))
        self.assertEqual(self.composed, [])

    def test_a_wake_is_kept_while_docker_gives_no_answer(self):
        self.status = "exited"
        self.assertFalse(self.step(NOW))
        self.status = None
        self.assertFalse(self.step(NOW + 20, **self.wake(NOW + 19)))   # not acted on, and not forgotten
        self.assertEqual(self.composed, [])
        self.status = "exited"
        self.assertTrue(self.step(NOW + 40, **self.wake(NOW + 19)))
        self.assertEqual(self.composed, [("up", "-d")])

    def test_a_wake_after_the_job_has_finished(self):
        self.start_job()
        self.finish()
        self.assertTrue(self.step(NOW + 300, **self.wake(NOW + 299)))
        self.assertEqual((self.composed, self.cmds), ([("up", "-d")], []))

    def test_the_same_wake_acts_once(self):
        self.status = "exited"
        self.step(NOW)
        self.assertTrue(self.step(NOW + 20, **self.wake(NOW + 19)))
        for i in range(3):                                           # still stopped (say the start failed): not again
            self.step(NOW + 40 + i, **self.wake(NOW + 19))
        self.assertEqual(self.composed, [("up", "-d")])

    def test_a_wake_from_before_this_boot_is_ignored(self):
        self.status = "exited"
        attrs = self.wake(NOW - 3)                                   # fresh, but there since before the agent started
        self.assertFalse(self.step(NOW, **attrs))
        self.assertTrue(self.step(NOW + 20, **attrs))
        self.running()
        self.assertFalse(self.step(NOW + 40, **attrs))
        self.assertEqual(self.composed, [])
        self.assertEqual(len(self.jobs), 1)

    def test_a_stale_or_garbage_wake_is_ignored(self):
        self.start_job()
        odd = [self.wake(NOW + 40 - self.a.WAKE_FRESH), self.wake(NOW - 86400), self.wake(1), self.wake(NOW + 86400),
               {"mc-wake": "garbage"}, {"mc-wake": ""}, {"mc-wake": "{"}, {"mc-wake": '{"v": 1, "at": "now"}'},
               {"mc-wake": '{"v": 2, "at": %d}' % (NOW + 39)}, {"mc-wake": json.dumps([NOW + 39])},
               {"mc-wake": '{"v": 1, "at": true}'}, {"mc-wake": '{"v": 1, "at": -1}'}]
        for attrs in odd:
            self.assertFalse(self.step(NOW + 40, **attrs), attrs)
        self.assertEqual((self.composed, self.cmds), ([], []))
        self.assertFalse(self.jobs[0][2].is_set())                   # the job goes on
        self.assertTrue(self.a._mapjob["thread"].is_alive())

    def test_a_wake_while_the_server_runs_does_nothing(self):
        self.step(NOW)
        self.assertFalse(self.step(NOW + 20, **self.wake(NOW + 19)))
        self.assertEqual(self.composed, [])
        self.status = "exited"                                       # and it is not kept for later
        self.assertFalse(self.step(NOW + 40, **self.wake(NOW + 19)))
        self.assertTrue(self.step(NOW + 60, **self.wake(NOW + 19)))
        self.running()
        self.assertEqual((self.composed, len(self.jobs)), ([], 1))

    def test_a_failed_start_does_not_leave_the_vm_held_on(self):
        def fail(*args, timeout=300):
            raise RuntimeError("docker compose up failed")
        self.a.compose = fail
        self.start_job()
        with self.assertRaises(RuntimeError):                        # do_run's loop catches and logs this
            self.step(NOW + 40, **self.wake(NOW + 39))
        self.assertFalse(os.path.exists(self.a.BUSY))
        self.assertFalse(self.a._mapjob["thread"].is_alive())
        self.assertFalse(self.step(NOW + 60, **self.wake(NOW + 39)))  # and the loop carries on

    def test_odd_metadata_never_raises(self):
        for status in ("running", "exited", None):
            self.status = status
            for attrs in ({}, {"mc-map": "", "mc-wake": ""}, {"mc-map": "{", "mc-wake": "{"},
                          {"mc-map": "[]", "mc-wake": "[]"}, {"mc-map": "null", "mc-wake": "null"},
                          {"mc-map": '{"v": 1}', "mc-wake": '{"v": 1}'}, {"mc-map": "\x00\xff", "mc-wake": "9" * 400},
                          {"mc-map": json.dumps(policy_doc(fields=[1])), "mc-wake": '{"v": 1, "at": 1e99}'}):
                self.a.map_step(self.applied, attrs, NOW)
        self.assertEqual(self.composed, [])


class Positions(MapCase):
    def answers(self, pos, dim):
        return lambda name, what: {"Pos": pos, "Dimension": dim}[what]

    def test_real_console_lines(self):
        m = self.a.POS_RE.fullmatch("Steve has the following entity data: [12.5d, 64.0d, -30.25d]")
        self.assertEqual(m.groups(), ("Steve", "12.5", "64.0", "-30.25"))
        # The line the server really printed in the stage-0 run, and the block that is: floor, not truncation.
        real = self.answers("spikebot has the following entity data: [1000.5d, 36.43749854448372d, 1000.5d]",
                            'spikebot has the following entity data: "minecraft:overworld"')
        self.assertEqual(self.a.player_position("spikebot", real), {"name": "spikebot", "dim": "over", "x": 1000, "y": 36, "z": 1000})
        low = self.answers("Steve has the following entity data: [-30.25d, -0.5d, -17.0d]", 'Steve has the following entity data: "minecraft:the_end"')
        self.assertEqual(self.a.player_position("Steve", low), {"name": "Steve", "dim": "end", "x": -31, "y": -1, "z": -17})
        m = self.a.POS_RE.fullmatch("a_B9 has the following entity data: [-1234567.123456789d, -64.0d, 29999999.5d]")
        self.assertEqual(m.groups(), ("a_B9", "-1234567.123456789", "-64.0", "29999999.5"))
        self.assertTrue(self.a.POS_RE.fullmatch("Steve has the following entity data: [0d, 0d, 0d]"))
        m = self.a.DIM_RE.fullmatch('Steve has the following entity data: "minecraft:the_nether"')
        self.assertEqual(m.groups(), ("Steve", "the_nether"))
        for dim in ("overworld", "the_nether", "the_end"):
            self.assertTrue(self.a.DIM_RE.fullmatch(f'Steve has the following entity data: "minecraft:{dim}"'))
        self.assertEqual(self.a.POS_DIMS, {"overworld": "over", "the_nether": "nether", "the_end": "end"})

    def test_lines_that_are_not_an_answer(self):
        pos, dim = "Steve has the following entity data: [1.0d, 2.0d, 3.0d]", \
            'Steve has the following entity data: "minecraft:overworld"'
        bad_pos = ["", "No entity was found", pos + "\n", pos + " ", " " + pos, pos + pos, pos.replace("d,", "f,"),
                   pos.replace("[", "[[]"), "Steve has the following entity data: [1.0d, 2.0d]",
                   "Steve has the following entity data: [1.0d, 2.0d, 3.0d, 4.0d]",
                   "Steve has the following entity data: [1.0E7d, 64.0d, 0.0d]",        # how the game prints 10 million
                   "Steve has the following entity data: [NaNd, 64.0d, 0.0d]",
                   "Steve has the following entity data: [Infinityd, 64.0d, 0.0d]",
                   "Steve has the following entity data: [1234567890.0d, 64.0d, 0.0d]",
                   "Steve has the following entity data: [--1.0d, 64.0d, 0.0d]",
                   "Steve has the following entity data: [1.0d,64.0d,0.0d]",
                   "ab has the following entity data: [1.0d, 2.0d, 3.0d]",              # not a player name
                   "A" * 17 + " has the following entity data: [1.0d, 2.0d, 3.0d]",
                   "St eve has the following entity data: [1.0d, 2.0d, 3.0d]",
                   "<Steve> Evil has the following entity data: [1.0d, 2.0d, 3.0d]",
                   "Steve has the following entity data: [1.0d, 2.0d, 3.0d]\nEvil has the following entity data: [9.0d, 9.0d, 9.0d]",
                   "\x1b[31mSteve has the following entity data: [1.0d, 2.0d, 3.0d]", dim]
        for line in bad_pos:
            self.assertIsNone(self.a.POS_RE.fullmatch(line), repr(line))
        bad_dim = ["", dim + "\n", dim + '"', dim.replace('"', ""), dim.replace("minecraft:", ""), pos,
                   'Steve has the following entity data: "somemod:mining_world"',
                   'Steve has the following entity data: "minecraft:overworld_caves"',
                   'Steve has the following entity data: "minecraft:OVERWORLD"',
                   'Steve has the following entity data: "minecraft:overworld" and "minecraft:the_end"',
                   'ab has the following entity data: "minecraft:overworld"',
                   'Steve has the following entity data: "minecraft:<script>"']
        for line in bad_dim:
            self.assertIsNone(self.a.DIM_RE.fullmatch(line), repr(line))

    def test_player_position(self):
        q = self.answers("Steve has the following entity data: [12.5d, 64.0d, 30.75d]",
                         'Steve has the following entity data: "minecraft:the_nether"')
        self.assertEqual(self.a.player_position("Steve", q), {"name": "Steve", "dim": "nether", "x": 12, "y": 64, "z": 30})
        q = self.answers("Steve has the following entity data: [-30.25d, -12.0d, -0.5d]",
                         'Steve has the following entity data: "minecraft:overworld"')
        p = self.a.player_position("Steve", q)
        self.assertEqual((p["dim"], p["y"]), ("over", -12))
        self.assertTrue(-31 <= p["x"] <= -30 and -1 <= p["z"] <= 0, p)     # within a block of where they stand
        self.assertTrue(all(type(p[k]) is int for k in "xyz"))
        self.assertEqual(sorted(p), ["dim", "name", "x", "y", "z"])

    def test_answers_that_are_refused(self):
        pos, dim = "Steve has the following entity data: [1.0d, 2.0d, 3.0d]", \
            'Steve has the following entity data: "minecraft:overworld"'
        other = pos.replace("Steve", "Alex_"), dim.replace("Steve", "Alex_")
        self.assertIsNotNone(self.a.player_position("Steve", self.answers(pos, dim)))
        for p, d in ((other[0], dim), (pos, other[1]), other,            # an answer about somebody else
                     ("", dim), (pos, ""), ("", ""), (dim, pos),
                     (pos, 'Steve has the following entity data: "somemod:mining_world"'),
                     ("Steve has the following entity data: [30000001.0d, 2.0d, 3.0d]", dim),    # outside the world
                     ("Steve has the following entity data: [1.0d, 2.0d, -30000001.0d]", dim),
                     ("Steve has the following entity data: [1.0d, 4097.0d, 3.0d]", dim),
                     ("Steve has the following entity data: [1.0d, -5000.0d, 3.0d]", dim),
                     ("Steve has the following entity data: [1.0E7d, 2.0d, 3.0d]", dim),
                     (pos + "\n" + pos, dim), ("No entity was found", "No entity was found")):
            self.assertIsNone(self.a.player_position("Steve", self.answers(p, d)), (p, d))
        edge = self.answers("Steve has the following entity data: [30000000.0d, 4096.0d, -30000000.0d]", dim)
        self.assertEqual(self.a.player_position("Steve", edge)["x"], 30_000_000)

    def test_console_query_is_a_fixed_command(self):
        cmds = []

        class R:
            returncode, stderr = 0, ""
            stdout = "\x1b[0mSteve has the following entity data: [1.0d, 2.0d, 3.0d]\x1b[0m\r\n"

        def run(args, timeout=120):
            cmds.append(args)
            return R()
        self.a.run = run
        self.assertEqual(self.a.console_query("Steve", "Pos"), "Steve has the following entity data: [1.0d, 2.0d, 3.0d]")
        self.assertEqual(cmds, [["docker", "exec", "mc", "rcon-cli", "data", "get", "entity", "Steve", "Pos"]])
        self.a.console_query("Steve", "Dimension")
        self.assertEqual(cmds[1][-2:], ["Steve", "Dimension"])
        for name, what in (("a b", "Pos"), ("@a", "Pos"), ("Steve", "Inventory"), ("Steve Pos", "Pos"), ("Steve\n", "Pos"),
                           ("", "Pos"), ("Steve", "Pos x"), ("x" * 17, "Dimension")):
            with self.assertRaises(AssertionError):
                self.a.console_query(name, what)
        self.assertEqual(len(cmds), 2)
        R.returncode = 1
        self.assertEqual(self.a.console_query("Steve", "Pos"), "")
        self.a.run = lambda args, timeout=120: None                   # docker didn't answer
        self.assertEqual(self.a.console_query("Steve", "Pos"), "")
        R.returncode, R.stdout = 0, "x" * 5000
        self.a.run = run
        self.assertEqual(len(self.a.console_query("Steve", "Pos")), 400)

    def test_player_position_through_the_console(self):
        class R:
            returncode, stderr, stdout = 0, "", ""

        def run(args, timeout=120):
            r = R()
            r.stdout = ('Alex_ has the following entity data: "minecraft:the_end"\n' if args[-1] == "Dimension"
                        else "Alex_ has the following entity data: [100.9d, 70.0d, 5.5d]\n")
            return r
        self.a.run = run
        self.assertEqual(self.a.player_position("Alex_"), {"name": "Alex_", "dim": "end", "x": 100, "y": 70, "z": 5})
        self.assertIsNone(self.a.player_position("Steve"))            # the console answered about someone else

    def test_positions_doc(self):
        def query(name, what):
            if name == "Gone":
                return "No entity was found"
            if name == "Modded":
                return ("Modded has the following entity data: [1.0d, 2.0d, 3.0d]" if what == "Pos"
                        else 'Modded has the following entity data: "somemod:moon"')
            return (f"{name} has the following entity data: [1.5d, 64.0d, 7.0d]" if what == "Pos"
                    else f'{name} has the following entity data: "minecraft:overworld"')
        asked = []

        def spy(name, what):
            asked.append(name)
            return query(name, what)
        doc = self.a.positions_doc(["Steve", "Gone", "bad name", "x" * 17, "ab", "Modded", "@a", "Alex_"], NOW + 0.7, spy)
        self.assertEqual(doc, {"v": 1, "at": NOW, "players": [
            {"name": "Steve", "dim": "over", "x": 1, "y": 64, "z": 7},
            {"name": "Alex_", "dim": "over", "x": 1, "y": 64, "z": 7}]})
        self.assertEqual(sorted(set(asked)), ["Alex_", "Gone", "Modded", "Steve"])   # odd names are never asked about
        self.assertEqual(self.a.positions_doc([], NOW, spy), {"v": 1, "at": NOW, "players": []})
        json.dumps(doc)

    def test_at_most_twenty_players(self):
        led = self.a.new_ledger()
        for i in range(30):
            led["players"][f"player{i:02d}"] = {"name": f"Player{i:02d}"}
            led["open"][f"player{i:02d}"] = NOW
        led["open"]["ghost"] = NOW                                    # online, but not in the ledger: left out
        self.a._stats["led"] = led
        names = self.a.online_names()
        self.assertEqual(len(names), self.a.MAX_POS_PLAYERS)
        self.assertEqual(names[:2], ["Player00", "Player01"])
        doc = self.a.positions_doc(names, NOW, lambda n, what: (
            f"{n} has the following entity data: [1.0d, 2.0d, 3.0d]" if what == "Pos"
            else f'{n} has the following entity data: "minecraft:the_end"'))
        self.assertEqual(len(doc["players"]), 20)
        self.assertLess(len(json.dumps(doc)), 2000)
        self.a._stats["led"] = None
        self.assertEqual(self.a.online_names(), [])
        self.a._stats["led"] = {"open": {"a": 1}}                    # a ledger that isn't whole
        self.assertEqual(self.a.online_names(), [])

    def test_the_loop_publishes_positions_and_one_empty_list(self):
        sent, state = [], {"names": ["Steve"], "running": True, "turns": 0}

        class Done(BaseException):
            pass

        def sleep(_s):
            state["turns"] += 1
            if state["turns"] == 2:
                state["names"] = []                                    # everybody left
            if state["turns"] == 5:
                raise Done()
        self.a.online_names = lambda: state["names"]
        self.a.container_running = lambda: state["running"]
        self.a.put_guest = lambda key, value, timeout=10: sent.append((key, value)) or True
        self.a.console_query = lambda name, what: (
            f"{name} has the following entity data: [1.0d, 2.0d, 3.0d]" if what == "Pos"
            else f'{name} has the following entity data: "minecraft:overworld"')
        with mock.patch.object(self.a.time, "sleep", sleep), self.assertRaises(Done):
            self.a.positions_loop()
        self.assertEqual([k for k, _ in sent], ["pos", "pos", "pos"])
        self.assertEqual([len(v["players"]) for _, v in sent], [1, 1, 0])    # then nothing more until someone joins
        self.assertEqual(sent[0][1]["players"][0], {"name": "Steve", "dim": "over", "x": 1, "y": 2, "z": 3})
        self.assertEqual(self.a._live["near"], [("over", 1, 3)])     # kept for the next live pass (not the height)

    def test_the_loop_keeps_at_most_sixteen_places(self):
        class Done(BaseException):
            pass

        def sleep(_s):
            raise Done()
        names = [f"Player{i:02d}" for i in range(20)]
        self.assertEqual(self.a._live["near"], [])
        self.a.online_names = lambda: names
        self.a.container_running = lambda: True
        self.a.put_guest = lambda key, value, timeout=10: True
        self.a.console_query = lambda name, what: (
            f"{name} has the following entity data: [{int(name[-2:])}.5d, 70.0d, -{int(name[-2:])}.5d]" if what == "Pos"
            else f'{name} has the following entity data: "minecraft:the_nether"')
        with mock.patch.object(self.a.time, "sleep", sleep), self.assertRaises(Done):
            self.a.positions_loop()
        self.assertEqual(self.a._live["near"], [("nether", i, -i - 1) for i in range(16)])
        # Only what player_position let through is ever there: one of three names and two whole numbers.
        self.assertTrue(all(d in self.a.MAP_DIMS and type(x) is int and type(z) is int for d, x, z in self.a._live["near"]))


# --------------------------------------------------------------------------
# The map while the game runs
# --------------------------------------------------------------------------

def live_doc(minutes=5, max_players=8, **over):
    return json.dumps({"v": 1, "minutes": minutes, "max_players": max_players, **over})


class ParseLive(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.a = load_agent()

    def test_minutes_and_the_most_players(self):
        self.assertEqual(self.a.parse_live(live_doc()), (5, 8))
        self.assertEqual(self.a.parse_live('{"v": 1, "minutes": 2, "max_players": 1, "more": "ignored"}'), (2, 1))
        self.assertEqual(self.a.parse_live(live_doc(60, 100)), (60, 100))

    def test_both_are_held_to_their_range(self):
        for minutes, want in ((1, 2), (2, 2), (3, 3), (59, 59), (60, 60), (61, 60), (10**9, 60)):
            self.assertEqual(self.a.parse_live(live_doc(minutes))[0], want, minutes)
        for most, want in ((-5, 1), (0, 1), (1, 1), (8, 8), (100, 100), (101, 100), (10**9, 100)):
            self.assertEqual(self.a.parse_live(live_doc(5, most))[1], want, most)

    def test_off(self):
        for minutes in (0, -1, -60):
            self.assertEqual(self.a.parse_live(live_doc(minutes)), (0, 0), minutes)

    def test_anything_odd_is_off(self):
        for raw in (None, "", "{", "garbage", "[]", "5", "null", '"5"', json.dumps([json.loads(live_doc())]),
                    '{"minutes": 5, "max_players": 8}', live_doc(v=2), live_doc(v="1"), live_doc(v=None), live_doc(v=0),
                    live_doc("5"), live_doc(5.5), live_doc(None), live_doc(True), live_doc([5]), live_doc({"n": 5}),
                    '{"v": 1, "minutes": 5.0, "max_players": 8}', '{"v": 1, "minutes": 1e1, "max_players": 8}',
                    live_doc(5, "8"), live_doc(5, 8.5), live_doc(5, None), live_doc(5, True), live_doc(5, [8]),
                    '{"v": 1, "minutes": 5}', '{"v": 1, "max_players": 8}', "{" * 5000, "\x00\xff"):
            self.assertEqual(self.a.parse_live(raw), (0, 0), raw)
        for raw in (5, 5.0, True, b'{"v":1,"minutes":5,"max_players":8}', ["x"], {"v": 1, "minutes": 5, "max_players": 8}):
            self.assertEqual(self.a.parse_live(raw), (0, 0), raw)     # not text at all: off, and no exception


class Lagging(MapCase):
    """server_lagging: the server's own complaint in its log, read with one fixed docker command."""

    def answer(self, code=0, out="", err=""):
        class R:
            returncode, stdout, stderr = code, out, err
        self.cmds = []
        self.a.run = lambda args, timeout=120: self.cmds.append((args, timeout)) or R()
        return self.a.server_lagging()

    def test_the_command_is_fixed_and_looks_back_ten_minutes(self):
        self.assertIs(self.answer(out="[12:00:00] [Server thread/INFO]: Steve joined the game\n"), False)
        self.assertEqual(self.cmds, [(["docker", "logs", "--since", "600s", "--tail", "400", "mc"], 30)])

    def test_cant_keep_up_on_either_stream(self):
        line = "[12:00:00] [Server thread/WARN]: Can't keep up! Is the server overloaded? Running 2500ms or 50 ticks behind\n"
        self.assertIs(self.answer(out="fine\n" + line + "fine\n"), True)
        self.assertIs(self.answer(err=line), True)                   # docker logs gives the container's stderr on stderr
        self.assertIs(self.answer(out="x", err="y" + line), True)

    def test_a_quiet_log_is_not_lag(self):
        for out, err in (("", ""), ("Done (12.3s)!\n", ""), ("can't keep up\n", "CAN'T KEEP UP!\n"), ("Cant keep up!", ""),
                         (None, None)):
            self.assertIs(self.answer(out=out, err=err), False, (out, err))

    # The live server (vanilla 26.4.1) at 16:40:54, as the world finished loading. The "Done" line is
    # the game's own wording, with the time put just before it; only the complaint is from the live log.
    DONE26 = '[16:40:52] [Server thread/INFO]: Done (21.508s)! For help, type "help"\n'
    LIVE = "[16:40:54] [Server thread/WARN]: Can't keep up! Is the server overloaded? Running 2185ms or 43 ticks behind\n"

    def test_what_every_start_says_is_not_lag(self):
        self.a._lag_said[0] = None
        self.assertIs(self.answer(out=self.DONE26 + self.LIVE), False)
        self.assertEqual(self.logs, ['live map: 1 "Can\'t keep up!" from the server\'s start not counted (before "Done" or within 60 s of it)'])
        self.assertIs(self.answer(out=self.DONE26 + self.LIVE), False)           # said once for that start
        self.assertEqual(len(self.logs), 1)
        # before "Done" (the world still loading), on the other stream, and Forge's line with its logger tag
        self.assertIs(self.answer(out=self.DONE26, err=self.LIVE.replace("16:40:54", "16:40:31")), False)
        forge = '[16:40:52] [Server thread/INFO] [minecraft/DedicatedServer]: Done (21.508s)! For help, type "help"\n'
        self.assertIs(self.answer(out=self.LIVE + forge + self.LIVE.replace(":54", ":59")), False)
        self.assertIs(self.answer(out=self.DONE26 + self.LIVE.replace("16:40:54", "16:41:52")), False)   # 60 s: the last second of it
        self.assertEqual(self.a.MAP_LAG_SETTLE, 60)
        # Paper's lines: the level inside the time's brackets, no thread
        paper = '[16:40:52 INFO]: Done (21.508s)! For help, type "help"\n'
        lag = "[16:40:54 WARN]: Can't keep up! Is the server overloaded? Running 2185ms or 43 ticks behind\n"
        self.assertIs(self.answer(out=paper + lag), False)
        self.assertIs(self.answer(out=paper + lag.replace("16:40:54", "16:41:53")), True)                # 61 s after
        self.assertIs(self.answer(out='[16:45:00 INFO]: <Steve> Done (1s)!\n' + lag.replace("16:40:54", "16:45:05")), True)
        # a start over midnight
        late = self.DONE26.replace("16:40:52", "23:59:30")
        self.assertIs(self.answer(out=late + self.LIVE.replace("16:40:54", "00:00:10")), False)
        self.assertIs(self.answer(out=late + self.LIVE.replace("16:40:54", "00:00:31")), True)
        self.assertEqual(len(self.logs), 2)                                      # another start: said again

    def test_real_overload_still_stops_the_pass(self):
        self.a._lag_said[0] = None
        self.assertIs(self.answer(out=self.DONE26 + self.LIVE.replace("16:40:54", "16:41:53")), True)    # 61 s after Done
        self.assertIs(self.answer(out=self.DONE26 + self.LIVE + self.LIVE.replace("16:40:54", "16:46:00")), True)   # at the start, and again later
        self.assertIs(self.answer(out=self.LIVE), True)                          # "Done" is more than ten minutes back
        self.assertIs(self.answer(out=self.DONE26 + "Can't keep up! Is the server overloaded?\n"), True)   # no time on the line
        self.assertEqual(self.logs, [])
        # Nobody's chat line is the server's "Done": theirs has the name after the colon.
        said = '[16:45:00] [Server thread/INFO]: <Steve> Done (1s)! For help, type "help"\n'
        self.assertIs(self.answer(out=said + self.LIVE.replace("16:40:54", "16:45:05")), True)
        self.assertIs(self.answer(out=said.replace("]: <", "]: [Not Secure] <") + self.LIVE.replace("16:40:54", "16:45:05")), True)
        # two starts in the ten minutes: the newer one counts
        again = self.DONE26.replace("16:40:52", "16:47:00")
        self.assertIs(self.answer(out=self.DONE26 + self.LIVE.replace("16:40:54", "16:46:00") + again), False)

    def test_no_answer_from_docker_means_wait(self):
        self.assertIs(self.answer(code=1, out="", err="Error: No such container: mc"), True)
        self.assertIs(self.answer(code=125), True)
        self.a.run = lambda args, timeout=120: None                  # docker did not answer in time
        self.assertIs(self.a.server_lagging(), True)


class LiveCase(MapCase):
    """live_step with the pass itself, the players online and the server's log as stand-ins."""

    def setUp(self):
        super().setUp()
        write(os.path.join(self.a.DATA, "world", "level.dat"))
        self.names, self.lag, self.asked, self.passes, self.cmds = ["Steve"], False, [], [], []
        self.release, self.started = threading.Event(), threading.Semaphore(0)
        self.real_names = self.a.online_names
        self.a.online_names = lambda: list(self.names)
        self.a.server_lagging = lambda: self.asked.append("lag") or self.lag
        self.free, self.image = 4_000_000_000, "mc-map:0123456789abcdef"
        self.a.mem_available = lambda: self.free
        self.a.map_image = lambda build=True: self.asked.append(("image", build)) or self.image

        def one_pass(world, policy, stop):
            self.passes.append((world, policy, stop))
            self.started.release()
            while not stop.is_set() and not self.release.is_set():
                stop.wait(0.01)
        self.a.run_live = one_pass
        self.a.run = lambda args, timeout=120: self.cmds.append(args)
        self.applied = {"rev": 1, "world": "world", "players": []}
        self.attrs = {"mc-map": json.dumps(policy_doc(exp=NOW + 10**6)), "mc-map-live": live_doc()}   # (due() goes far ahead)
        self.now = NOW
        self.addCleanup(self.finish)

    def finish(self):
        self.release.set()
        th = self.a._live["thread"]
        if th:
            th.join(5)
            self.assertFalse(th.is_alive())
        self.release.clear()

    def look(self, now=None, starting=False, **attrs):
        return self.a.live_step(self.applied, dict(self.attrs, **attrs), self.now if now is None else now, starting)

    def due(self, **attrs):
        """A look an hour after the last one: whatever the interval, it is over."""
        self.now += 3600
        return self.look(**attrs)

    def a_pass(self):
        """One whole pass, started now and ended."""
        self.assertEqual(self.look(), "")
        self.assertTrue(self.started.acquire(timeout=10))
        self.finish()

    def uploaded(self):
        write(os.path.join(self.a.MAPS, ".uploaded-world.json"), b'{"over/0/0_0.png": 1, "map.json": 2}')

    def test_a_world_has_a_map_once_a_tile_went_up(self):
        # (review) The record is written by every upload, the two JSON files included: only a tile counts.
        self.assertFalse(self.a.has_map("world"))
        for raw in (b"{}", b'{"map.json": 1, "markers.json": 2}', b"[]", b"not json", b'{"x.png": 1'):
            write(os.path.join(self.a.MAPS, ".uploaded-world.json"), raw)
            self.assertFalse(self.a.has_map("world"), raw)
        self.uploaded()
        self.assertTrue(self.a.has_map("world"))
        self.assertFalse(self.a.has_map("other"))


class LiveStep(LiveCase):
    def test_a_pass_starts_when_someone_plays_and_nothing_is_in_the_way(self):
        self.assertEqual(self.look(), "")
        self.assertTrue(self.started.acquire(timeout=10))
        (world, policy, stop), = self.passes
        self.assertEqual((world, policy), ("world", self.policy))
        self.assertFalse(stop.is_set())
        th = self.a._live["thread"]
        self.assertEqual((th.name, th.daemon, th.is_alive()), ("live-map", True, True))
        self.assertIs(self.a._live["stop"], stop)
        self.assertEqual(self.a._live["began"], NOW)
        self.assertEqual(self.asked, ["lag", ("image", False)])      # the server's log was looked at first; nothing is built
        # Nothing of the end-of-session job is touched: the VM is not held on, the page is told nothing.
        self.assertFalse(os.path.exists(self.a.BUSY))
        self.assertEqual(self.a._map, {"state": None, "at": 0})
        self.assertEqual((self.a._mapjob["thread"], self.a._mapjob["down_told"], self.a._mapjob["done"]), (None, False, False))
        self.assertEqual(self.logs, [])

    def test_off(self):
        for raw in (None, "", live_doc(0), live_doc(-5), "garbage", live_doc(v=2), live_doc("5")):
            attrs = dict(self.attrs)
            attrs.pop("mc-map-live")
            if raw is not None:
                attrs["mc-map-live"] = raw
            for i in range(3):
                self.assertEqual(self.a.live_step(self.applied, attrs, NOW + 3600 * i), "off", raw)
        self.assertEqual((self.passes, self.asked, self.cmds, self.logs), ([], [], [], []))
        self.assertIsNone(self.a._live["thread"])

    def test_one_pass_at_a_time(self):
        self.assertEqual(self.look(), "")
        self.assertTrue(self.started.acquire(timeout=10))
        limit = self.a.MAP_LIVE_SECONDS + self.a.MAP_LIVE_UPLOAD_SECONDS + 60
        self.assertEqual(limit, 165)
        for later in (1, 20, 119, 120, 121, limit):                  # however often it is looked at, interval over or not
            self.assertEqual(self.look(NOW + later), "running", later)
        self.assertEqual(len(self.passes), 1)
        self.assertFalse(self.passes[0][2].is_set())
        self.assertEqual(self.cmds, [])
        self.assertEqual(self.look(NOW + limit, **{"mc-map-live": live_doc(0)}), "running")   # switched off meanwhile: it ends by itself

    def test_a_pass_that_overstays_is_stopped(self):
        self.assertEqual(self.look(), "")
        self.assertTrue(self.started.acquire(timeout=10))
        th, stop = self.a._live["thread"], self.passes[0][2]
        self.assertEqual(self.look(NOW + 166), "running")
        self.assertTrue(stop.is_set())
        self.assertEqual(self.cmds, [["docker", "kill", "mc-map"]])
        th.join(5)                                                   # (review) the settings loop does not wait for it
        self.assertFalse(th.is_alive())
        self.assertEqual(len(self.passes), 1)
        self.assertEqual(self.look(NOW + 3600), "")                  # and the next one in its turn
        self.assertTrue(self.started.acquire(timeout=10))
        self.assertIsNot(self.a._live["stop"], stop)

    def test_no_pass_without_memory_to_spare(self):
        # (review) The game has nearly all of the VM's memory: a pass starts only with room for it.
        for free in (0, 511_999_999, None):
            self.free = free
            self.assertEqual(self.due(), "memory", free)
        self.assertEqual(self.passes, [])
        self.assertEqual(self.logs, ["live map: no pass (memory: 0 MB available, 512 MB needed)",     # every time, with the figure
                                     "live map: no pass (memory: 511 MB available, 512 MB needed)",
                                     "live map: no pass (memory: unknown available, 512 MB needed)"])
        self.free = 512_000_000
        self.assertEqual(self.due(), "")
        self.assertTrue(self.started.acquire(timeout=10))

    def test_mem_available_reads_the_kernels_figure(self):
        real = load_agent().mem_available
        got = real()
        self.assertTrue(got is None or got > 0)                      # (None where there is no /proc/meminfo)

    def test_no_pass_until_the_image_is_there_and_none_is_built(self):
        self.image = None
        self.assertEqual(self.due(), "image")
        self.assertEqual(self.passes, [])
        self.assertEqual([a for a in self.asked if a != "lag"], [("image", False)])
        self.assertEqual(self.logs, ["live map: no pass (image)"])
        self.image = "mc-map:0123456789abcdef"
        self.assertEqual(self.due(), "")
        self.assertTrue(self.started.acquire(timeout=10))

    def test_stop_live(self):
        self.a.stop_live()                                           # no pass: nothing to do, and no docker call
        self.assertEqual(self.cmds, [])
        self.assertEqual(self.look(), "")
        self.assertTrue(self.started.acquire(timeout=10))
        th = self.a._live["thread"]
        self.a.stop_live()
        self.assertTrue(self.passes[0][2].is_set())
        self.assertEqual(self.cmds, [["docker", "kill", "mc-map"]])
        th.join(5)
        self.assertFalse(th.is_alive())
        self.a.stop_live()                                           # already ended: nothing more
        self.assertEqual(len(self.cmds), 1)

    def test_stopping_the_map_job_stops_a_live_pass_too(self):
        self.assertEqual(self.look(), "")
        self.assertTrue(self.started.acquire(timeout=10))
        th = self.a._live["thread"]
        self.a.stop_map_job()                                        # the server is being started, or the world switched
        self.assertTrue(self.passes[0][2].is_set())
        th.join(5)
        self.assertFalse(th.is_alive())
        self.assertEqual(self.cmds, [["docker", "kill", "mc-map"]])
        self.assertEqual(self.logs, [])                              # (there was no end-of-session job to speak of)

    def test_not_while_the_server_starts_a_world_is_switched_or_something_holds_the_vm(self):
        self.assertEqual(self.look(starting=True), "busy")
        self.a._switching = True
        self.assertEqual(self.look(), "busy")
        self.a._switching = False
        write(self.a.BUSY)                                           # an export, a wake, the full pass
        self.assertEqual(self.look(), "busy")
        self.assertEqual((self.passes, self.asked, self.logs), ([], [], []))
        os.remove(self.a.BUSY)
        self.assertEqual(self.look(), "")                            # the wait cost nothing: at the next look it goes
        self.assertTrue(self.started.acquire(timeout=10))
        self.assertFalse(os.path.exists(self.a.BUSY))                # and it took no hold of its own

    def test_until_the_world_has_a_map_a_look_every_two_minutes(self):
        self.a_pass()
        self.assertFalse(os.path.exists(os.path.join(self.a.MAPS, ".uploaded-world.json")))
        for later in (1, 60, 119):
            self.assertEqual(self.look(NOW + later), "wait", later)
        self.assertEqual(len(self.passes), 1)
        self.assertEqual(self.look(NOW + 120), "")
        self.assertTrue(self.started.acquire(timeout=10))
        self.assertEqual(len(self.passes), 2)

    def test_two_minutes_at_most_whatever_the_setting(self):
        self.attrs["mc-map-live"] = live_doc(60)
        self.a_pass()
        self.assertEqual(self.look(NOW + 119), "wait")
        self.assertEqual(self.look(NOW + 120), "")
        self.assertTrue(self.started.acquire(timeout=10))

    def test_then_as_often_as_the_setting_says(self):
        self.uploaded()
        self.a_pass()
        for later in (1, 120, 299):
            self.assertEqual(self.look(NOW + later), "wait", later)
        self.assertEqual(self.look(NOW + 300), "")
        self.assertTrue(self.started.acquire(timeout=10))
        self.finish()
        self.assertEqual(self.look(NOW + 300 + 20 * 60 - 1, **{"mc-map-live": live_doc(20)}), "wait")
        self.assertEqual(self.look(NOW + 300 + 20 * 60, **{"mc-map-live": live_doc(20)}), "")
        self.assertTrue(self.started.acquire(timeout=10))
        self.assertEqual(len(self.passes), 3)

    def test_another_worlds_record_is_not_this_worlds_map(self):
        write(os.path.join(self.a.MAPS, ".uploaded-two.json"), b"{}")
        self.a_pass()
        self.assertEqual(self.look(NOW + 120), "")                   # still the short interval
        self.assertTrue(self.started.acquire(timeout=10))

    def test_nobody_has_played_since_the_last_pass(self):
        self.names = []
        for _ in range(3):
            self.assertEqual(self.due(), "nobody")
        # Nothing done or asked, and said once (not at every look): the journal shows why no map is drawn.
        self.assertEqual((self.passes, self.asked, self.logs), ([], [], ["live map: no pass (nobody)"]))
        self.assertEqual(self.look(self.now + 119), "wait")          # and the look counted as this interval's

    def test_someone_who_came_and_went_between_two_looks_still_gets_a_pass(self):
        self.names = []
        self.assertEqual(self.due(), "nobody")
        self.names = ["Steve"]
        self.assertEqual(self.look(self.now + 20), "wait")           # seen at a look in between ...
        self.assertIs(self.a._live["seen"], True)
        self.names = []
        self.assertEqual(self.due(), "")                             # ... so what they built is drawn
        self.assertTrue(self.started.acquire(timeout=10))
        self.finish()
        self.assertIs(self.a._live["seen"], False)
        self.assertEqual(self.due(), "nobody")                       # once: nothing has changed since
        self.assertEqual(len(self.passes), 1)

    def test_while_people_stay_on_every_interval_gets_a_pass(self):
        self.uploaded()
        for i in range(3):
            self.assertEqual(self.due(), "", i)
            self.assertTrue(self.started.acquire(timeout=10))
            self.finish()
        self.assertEqual(len(self.passes), 3)

    def test_seen_is_noted_even_while_live_is_off_or_the_vm_is_busy(self):
        self.assertEqual(self.look(**{"mc-map-live": live_doc(0)}), "off")
        self.assertIs(self.a._live["seen"], True)
        self.a._live["seen"] = False
        self.assertEqual(self.look(starting=True), "busy")
        self.assertIs(self.a._live["seen"], True)

    def test_more_players_than_the_limit(self):
        self.names = [f"Player{i}" for i in range(9)]
        self.assertEqual(self.due(), "players")
        self.assertEqual(self.due(), "players")
        self.assertEqual(self.logs, ["live map: no pass (players)"])  # said once, not every interval
        self.assertEqual((self.passes, self.asked), ([], []))
        self.names = self.names[:8]                                  # exactly the limit is not over it
        self.assertEqual(self.due(), "")
        self.assertTrue(self.started.acquire(timeout=10))
        self.finish()
        self.names = ["Steve", "Alex"]
        self.assertEqual(self.due(**{"mc-map-live": live_doc(5, 1)}), "players")

    def test_the_boots_allowance_of_files_and_bytes(self):
        self.a._live["files"] = self.a.MAP_LIVE_FILES
        self.assertEqual(self.due(), "limit")
        self.a._live.update(files=0, bytes=self.a.MAP_LIVE_BYTES)
        self.assertEqual(self.due(), "limit")
        self.assertEqual(self.logs, ["live map: no pass (limit)"])
        self.assertEqual((self.passes, self.asked), ([], []))
        self.a._live.update(files=self.a.MAP_LIVE_FILES - 1, bytes=self.a.MAP_LIVE_BYTES - 1)
        self.assertEqual(self.due(), "")
        self.assertTrue(self.started.acquire(timeout=10))

    def test_no_pass_without_this_worlds_upload_policy(self):
        for raw in (None, "", "garbage", json.dumps(policy_doc(exp=NOW - 5)), json.dumps(policy_doc("two")),
                    json.dumps(policy_doc(prefix="maptiles/")), json.dumps(old_policy_doc())):
            attrs = {"mc-map-live": live_doc()}
            if raw is not None:
                attrs["mc-map"] = raw
            self.now += 3600
            self.assertEqual(self.a.live_step(self.applied, attrs, self.now), "policy", raw)
        self.assertEqual(self.logs, ["live map: no pass (policy)"])
        self.assertEqual((self.passes, self.asked), ([], []))        # nothing is drawn that could not go up
        self.assertEqual(self.a.live_step(self.applied, dict(self.attrs, **{"mc-map": json.dumps(policy_doc(exp=self.now + 4000))}),
                                          self.now + 3600), "")
        self.assertTrue(self.started.acquire(timeout=10))

    def test_no_pass_for_a_folder_that_is_not_a_world(self):
        os.makedirs(os.path.join(self.a.DATA, "mods"))               # a folder, but no level.dat
        os.symlink(os.path.join(self.a.DATA, "world"), os.path.join(self.a.DATA, "linked"))
        for world in ("mods", "linked", "missing"):
            self.applied = {"rev": 1, "world": world, "players": []}
            self.assertEqual(self.due(**{"mc-map": json.dumps(policy_doc(world, exp=self.now + 4000))}), "policy", world)
        self.assertEqual(self.passes, [])

    def test_no_pass_while_the_server_cannot_keep_up(self):
        self.lag = True
        self.assertEqual(self.due(), "lag")
        self.assertEqual(self.due(), "lag")
        self.assertEqual(self.logs, ["live map: no pass (lag)"])
        self.assertEqual((self.passes, self.asked), ([], ["lag", "lag"]))
        self.assertEqual(self.look(self.now + 119), "wait")          # not asked again before the next interval
        self.assertEqual(len(self.asked), 2)
        self.lag = False
        self.assertEqual(self.due(), "")
        self.assertTrue(self.started.acquire(timeout=10))

    def test_the_log_is_only_read_when_everything_else_allows_a_pass(self):
        self.names = [f"Player{i}" for i in range(9)]
        self.due()
        self.names = ["Steve"]
        self.a._live["files"] = self.a.MAP_LIVE_FILES
        self.due()
        self.a._live["files"] = 0
        self.due(**{"mc-map": ""})
        self.a._live["seen"] = False
        self.names = []
        self.due()
        self.assertEqual(self.asked, [])

    def test_a_reason_is_said_again_after_it_has_changed(self):
        self.names = [f"Player{i}" for i in range(9)]
        self.due()
        self.due()
        self.names = ["Steve"]
        self.lag = True
        self.due()
        self.lag = False
        self.assertEqual(self.due(), "")                             # a pass: the slate is clean
        self.assertTrue(self.started.acquire(timeout=10))
        self.finish()
        self.names = [f"Player{i}" for i in range(9)]
        self.due()
        self.assertEqual(self.logs, ["live map: no pass (players)", "live map: no pass (lag)", "live map: no pass (players)"])

    def test_odd_metadata_never_raises(self):
        for attrs in ({}, {"mc-map-live": "", "mc-map": ""}, {"mc-map-live": "{", "mc-map": "{"},
                      {"mc-map-live": "[]"}, {"mc-map-live": "null"}, {"mc-map-live": '{"v": 1}'},
                      {"mc-map-live": "\x00\xff", "mc-map": "\x00"}, {"mc-map-live": live_doc(1e99)},
                      {"mc-map-live": live_doc(), "mc-map": json.dumps(policy_doc(fields=[1]))}):
            self.now += 3600
            self.assertIn(self.a.live_step(self.applied, attrs, self.now), ("off", "policy"), attrs)
        self.assertEqual(self.passes, [])


class LiveOnMinecraft26(LiveCase):
    """The lines a real vanilla 26.4.1 server wrote, through the real ledger: the live map used
    to see nobody (the join carries "System chat: " there) and never drew."""

    JOIN = "[02:25:10] [Server thread/INFO]: System chat: HallowedYves joined the game\n"
    LEAVE = "[02:40:00] [Server thread/INFO]: System chat: HallowedYves left the game\n"

    def setUp(self):
        super().setUp()
        self.a.online_names = self.real_names
        self.log = os.path.join(self.tmp.name, "latest.log")
        self.a._stats["led"] = self.led = self.a.new_ledger()

    def tick(self, text):
        with open(self.log, "a") as f:
            f.write(text)
        self.now += 20
        return self.a.stats_tick(self.led, self.now, 20, self.log, run="2026-12-25T02:23:00Z")

    def ping(self, n, names_seen=False, times=1):
        """What BackupWatch notes each minute from the status ping."""
        for _ in range(times):
            self.a._ping.update(n=n, at=self.now, odd=self.a._ping["odd"] + 1 if n > len(self.a.online_names()) else 0)

    def test_the_join_is_seen_and_a_pass_runs_and_the_leave_ends_it(self):
        self.tick("[02:23:30] [Server thread/INFO]: Starting minecraft server version 26.4.1\n")
        self.assertEqual((self.a.online_names(), self.due()), ([], "nobody"))
        self.assertEqual(self.tick(self.JOIN), [("HallowedYves", "joined")])
        self.assertEqual(self.a.online_names(), ["HallowedYves"])
        self.assertEqual(self.due(), "")                              # the pass the live server never got
        self.assertTrue(self.started.acquire(timeout=10))
        self.finish()
        self.uploaded()
        self.assertEqual(self.due(), "")                              # still on: the next interval too
        self.assertTrue(self.started.acquire(timeout=10))
        self.finish()
        self.assertEqual(self.tick(self.LEAVE), [("HallowedYves", "left")])
        self.assertEqual(self.a.online_names(), [])
        self.assertEqual(self.due(), "")                              # what they built last is drawn once more
        self.assertTrue(self.started.acquire(timeout=10))
        self.finish()
        self.assertEqual((self.due(), self.due()), ("nobody", "nobody"))
        self.assertEqual((len(self.passes), self.logs), (3, ["live map: no pass (nobody)", "live map: no pass (nobody)"]))

    def test_the_ping_decides_when_the_log_shows_nobody(self):
        # A join worded in a way the agent doesn't know: no names, but the server says one player.
        self.tick("[02:25:10] [Server thread/INFO]: Some new wording: HallowedYves came in\n")
        self.assertEqual(self.a.online_names(), [])
        self.now += 3600
        self.ping(1, times=2)
        self.assertEqual(self.look(), "")
        self.assertTrue(self.started.acquire(timeout=10))
        self.finish()
        said = "map: the server reports 1 players but the log shows none joining: drawing anyway"
        self.assertEqual(self.logs, [said])                           # no names in it
        self.uploaded()
        self.now += 300
        self.ping(1)
        self.assertEqual(self.look(), "")                             # and again while they stay ...
        self.assertTrue(self.started.acquire(timeout=10))
        self.finish()
        self.assertEqual(self.logs, [said])                           # ... said once in ten minutes
        # More than the setting allows, by the count alone.
        self.now += 300
        self.ping(99)
        self.assertEqual(self.look(), "players")
        # A ping that is old says nothing; nor does one of nobody.
        self.assertEqual(self.due(), "")                              # (seen at the look before)
        self.assertTrue(self.started.acquire(timeout=10))
        self.finish()
        self.assertEqual(self.due(), "nobody")
        self.ping(0)
        self.assertEqual(self.due(), "nobody")

    def test_the_larger_count_is_the_one_the_limit_goes_by(self):
        # (review) The log caught one join and missed two: the server's own count is not ignored.
        two = {"mc-map-live": live_doc(max_players=2)}
        self.tick(self.JOIN)
        self.assertEqual(self.a.online_names(), ["HallowedYves"])
        self.now += 3600
        self.ping(3, times=2)
        self.assertEqual(self.look(**two), "players")
        self.assertEqual(self.logs, ["live map: no pass (players)"])
        # A ping that is old says nothing: one name, within the limit.
        self.now += 181
        self.assertEqual(self.look(**two), "")
        self.assertTrue(self.started.acquire(timeout=10))
        self.finish()
        self.uploaded()
        # A ping lower than the names: the names win.
        self.tick("[02:26:00] [Server thread/INFO]: System chat: kitashi69 joined the game\n"
                  "[02:26:01] [Server thread/INFO]: System chat: Pip_Harlow joined the game\n")
        self.now += 3600
        self.ping(1)
        self.assertEqual((len(self.a.online_names()), self.a._ping["odd"]), (3, 0))
        self.assertEqual(self.look(**two), "players")
        # Within the limit but still more than the log knows of: drawn, and said (no names).
        self.now += 3600
        self.ping(5, times=2)
        self.logs.clear()
        self.assertEqual(self.look(**{"mc-map-live": live_doc(max_players=8)}), "")
        self.assertTrue(self.started.acquire(timeout=10))
        self.finish()
        self.assertEqual(self.logs, ["map: the server reports 5 players but the log shows fewer: drawing anyway"])

    def test_one_ping_ahead_of_the_log_is_no_disagreement(self):
        self.now += 3600
        self.ping(1)                                                  # the ping came before the log was read
        self.assertEqual(self.look(), "")
        self.assertTrue(self.started.acquire(timeout=10))
        self.finish()
        self.assertEqual(self.logs, [])
        self.tick(self.JOIN)
        self.ping(1)
        self.assertEqual(self.a._ping["odd"], 0)

    def test_the_watch_notes_the_ping_each_minute(self):
        a = self.a

        class Stop(Exception):
            pass

        def nap(s):
            raise Stop()
        real = a.time.sleep
        a.time.sleep = nap
        self.addCleanup(setattr, a.time, "sleep", real)
        a.container_running = lambda: True
        a.online_players = lambda: 2
        a.put_guest = lambda *x, **k: True
        watch = a.BackupWatch(log_path=self.log, chg_file=os.path.join(self.tmp.name, "chg"))
        with self.assertRaises(Stop):
            watch.run()
        self.assertEqual((a._ping["n"], a._ping["odd"]), (2, 1))
        self.assertLess(abs(a._ping["at"] - time.time()), 5)
        a.online_players = lambda: None                               # the server didn't answer: nobody, as far as this goes
        with self.assertRaises(Stop):
            watch.run()
        self.assertEqual((a._ping["n"], a._ping["odd"]), (0, 0))

    def test_no_names_means_no_places_not_wrong_ones(self):
        sent = []
        self.a.put_guest = lambda key, doc: sent.append((key, doc)) or True
        self.a.container_running = lambda: True

        class Stop(Exception):
            pass

        def nap(s):
            raise Stop()
        real = self.a.time.sleep
        self.a.time.sleep = nap
        self.addCleanup(setattr, self.a.time, "sleep", real)
        self.ping(1, times=2)
        with self.assertRaises(Stop):
            self.a.positions_loop()
        self.assertEqual([(k, d["players"]) for k, d in sent], [("pos", [])])
        self.assertEqual(self.cmds, [])                               # nobody was asked where they are


class RunLive(MapCase):
    """run_live: one pass. Draw what changed, upload it, tell the page the map has moved."""

    def setUp(self):
        super().setUp()
        self.calls, self.told, self.lives = [], [], []
        self.drawn, self.uploaded, self.sent = True, True, (3, 100)
        self.stop = threading.Event()
        self.a.report_again = lambda: self.told.append(self.a._live["v"])

        def draw(world, out, stop, seconds, live=False):
            self.calls.append(("draw", world, out, stop, seconds, live))
            if isinstance(self.drawn, Exception):
                raise self.drawn
            return self.drawn

        def upload(world, policy, out, stop, seconds, count=None, most=None, live=False):
            self.lives.append(live)
            self.calls.append(("upload", world, policy, out, stop, seconds, most))
            if isinstance(self.uploaded, Exception):
                raise self.uploaded
            count["files"] += self.sent[0]
            count["bytes"] += self.sent[1]
            return self.uploaded
        self.a.draw_map, self.a.upload_map = draw, upload

    def run_live(self):
        self.calls.clear()
        self.a.run_live("world", self.policy, self.stop)

    def test_drawn_uploaded_and_said(self):
        before = int(time.time())
        self.run_live()
        self.assertEqual(self.calls, [("draw", "world", self.out, self.stop, 45, True),
                                      ("upload", "world", self.policy, self.out, self.stop, 60, (20000, 1_000_000_000))])
        self.assertEqual((self.a._live["files"], self.a._live["bytes"]), (3, 100))
        self.assertTrue(before <= self.a._live["v"] <= int(time.time()))
        self.assertIs(type(self.a._live["v"]), int)
        self.assertEqual(self.told, [self.a._live["v"]])             # the report goes out again, with the new version in it

    def test_it_holds_nothing_and_changes_no_job_state(self):
        job = dict(self.a._mapjob)
        self.run_live()
        self.assertFalse(os.path.exists(self.a.BUSY))                # never made ...
        write(self.a.BUSY)
        self.run_live()
        self.assertTrue(os.path.exists(self.a.BUSY))                 # ... and never taken away: it is someone else's
        self.assertEqual(self.a._map, {"state": None, "at": 0})      # the page's "drawing"/"uploading" are the full pass's
        self.assertEqual(self.a._mapjob, job)

    def test_each_pass_has_what_is_left_of_the_boots_allowance(self):
        self.run_live()
        self.sent = (5, 1000)
        self.run_live()
        self.assertEqual(self.calls[1][6], (20000 - 3, 1_000_000_000 - 100))
        self.assertEqual((self.a._live["files"], self.a._live["bytes"]), (8, 1100))
        self.run_live()
        self.assertEqual(self.calls[1][6], (20000 - 8, 1_000_000_000 - 1100))

    def test_nothing_new_means_nothing_said(self):
        self.sent = (0, 0)
        self.run_live()
        self.assertEqual([c[0] for c in self.calls], ["draw", "upload"])
        self.assertEqual((self.a._live["v"], self.told), (0, []))    # open map pages are not sent looking for nothing
        self.sent = (1, 10)
        self.run_live()
        first = self.a._live["v"]
        self.assertEqual(self.told, [first])
        self.sent = (0, 0)
        self.run_live()
        self.assertEqual((self.a._live["v"], self.told), (first, [first]))

    def test_part_of_an_upload_still_counts_and_is_said(self):
        self.uploaded = False                                        # out of time, or one file refused
        self.run_live()
        self.assertEqual((self.a._live["files"], self.a._live["bytes"]), (3, 100))
        self.assertEqual(len(self.told), 1)

    def test_a_failed_draw_is_not_uploaded(self):
        self.drawn = False
        self.run_live()
        self.assertEqual([c[0] for c in self.calls], ["draw"])
        self.assertEqual((self.a._live["v"], self.a._live["files"], self.told, self.logs), (0, 0, [], []))

    def test_stopped_while_drawing_nothing_goes_up(self):
        self.a.draw_map = lambda world, out, stop, seconds, live=False: stop.set() or True
        self.run_live()
        self.assertEqual((self.calls, self.a._live["v"], self.told), ([], 0, []))

    def test_whatever_goes_wrong_is_only_a_pass_missed(self):
        for drawn, uploaded in ((RuntimeError("docker fell over"), True), (OSError("disk"), True), (True, RuntimeError("tls")),
                                (True, KeyError("png"))):
            self.drawn, self.uploaded = drawn, uploaded
            self.logs.clear()
            self.run_live()                                          # and it does not raise
            self.assertEqual(len(self.logs), 1)
            self.assertTrue(self.logs[0].startswith("live map failed: "), self.logs)
        self.assertEqual((self.a._live["v"], self.told), (0, []))
        self.assertFalse(os.path.exists(self.a.BUSY))

    def test_the_version_is_in_the_report_once_there_is_one(self):
        sent = []
        self.a.put_guest = lambda key, value, timeout=10: sent.append((key, value)) or True
        applied = {"rev": 1, "world": "world", "players": []}
        self.a.report(applied)
        self.assertNotIn("mapv", sent[-1][1])                        # nothing has changed this boot: nothing to say
        self.a._live["v"] = 1_800_000_123
        self.a.report(applied)
        self.assertEqual((sent[-1][0], sent[-1][1]["mapv"]), ("state", 1_800_000_123))
        self.assertNotIn("map", sent[-1][1])                         # not the end-of-session job's state
        self.a.report_again()
        self.assertEqual(sent[-1][1]["mapv"], 1_800_000_123)
        json.dumps(sent[-1][1])


class RunLiveAndUpload(MapCase):
    """run_live with the real upload_map behind it; only the drawing and the connection are stand-ins."""

    def setUp(self):
        super().setUp()
        self.tile("over/0/0_0.png", b"tile one")
        self.tile("over/1/0_0.png", b"tile two")
        self.tile("map.json", b'{"v":1,"dims":{}}')
        self.tile("state.json", b'{"v":1}')
        self.gcs, self.told, self.stop = FakeStorage(), [], threading.Event()
        self.a.report_again = lambda: self.told.append(self.a._live["v"])
        self.a.draw_map = lambda world, out, stop, seconds, live=False: True
        patch = mock.patch.object(self.a.http.client, "HTTPSConnection", lambda *a, **k: self.gcs)
        patch.start()
        self.addCleanup(patch.stop)

    def test_only_what_changed_goes_up_and_the_version_moves_only_then(self):
        self.a.run_live("world", self.policy, self.stop)
        # A live pass uploads beside the session's set, never over it.
        self.assertEqual(self.gcs.keys(), ["maptiles/world/live/over/0/0_0.png", "maptiles/world/live/over/1/0_0.png",
                                           "maptiles/world/live/map.json"])
        self.assertEqual((self.a._live["files"], self.a._live["bytes"]), (3, 8 + 8 + 17))
        first = self.a._live["v"]
        self.assertTrue(first)
        self.assertTrue(os.path.exists(os.path.join(self.a.MAPS, ".live-uploaded-world.json")))   # this world has a map now
        self.assertFalse(os.path.exists(os.path.join(self.a.MAPS, ".uploaded-world.json")))      # (the session's set: untouched)
        self.assertTrue(self.a.has_map("world"))
        self.gcs.requests.clear()
        self.a._live["v"] = 5                                        # (so a move would show)
        self.a.run_live("world", self.policy, self.stop)             # nothing drawn anew: nothing sent, nothing said
        self.assertEqual((self.gcs.requests, self.a._live["v"], len(self.told)), ([], 5, 1))
        self.tile("over/0/0_0.png", b"tile one, redrawn")
        self.tile("map.json", b'{"v":1,"dims":{"over":{}}}')
        self.a.run_live("world", self.policy, self.stop)
        self.assertEqual(self.gcs.keys(), ["maptiles/world/live/over/0/0_0.png", "maptiles/world/live/map.json"])   # the index last
        self.assertGreaterEqual(self.a._live["v"], first)
        self.assertEqual((self.a._live["files"], len(self.told)), (5, 2))

    def test_a_file_the_sessions_set_already_has_is_not_uploaded_again(self):
        # Only what differs from the session's set goes to the live folder.
        out = os.path.join(self.a.MAPS, "world")
        names = self.a.map_files(out)
        self.assertGreater(len(names), 1)
        record = {}
        for name in names:
            if os.path.exists(os.path.join(out, name)):
                with open(os.path.join(out, name), "rb") as f:
                    record[name] = zlib.crc32(f.read())
        changed = next(n for n in names if n.endswith(".png"))
        record[changed] ^= 1                                           # the session's set has another picture there
        write(os.path.join(self.a.MAPS, ".uploaded-world.json"), json.dumps(record).encode())
        count = {"files": 0, "bytes": 0}
        self.assertTrue(self.a.upload_map("world", self.policy, out, self.stop, 60, count=count, live=True))
        self.assertEqual(self.gcs.keys(), ["maptiles/world/live/" + changed])
        self.assertEqual(count["files"], 1)
        with open(os.path.join(self.a.MAPS, ".uploaded-world.json")) as f:
            self.assertEqual(json.load(f), record)                     # the session's record is not a live pass's to write
        # The pass after the session still uploads to the session's own folder.
        self.gcs.requests.clear()
        self.assertTrue(self.a.upload_map("world", self.policy, out, self.stop, 60))
        self.assertEqual(self.gcs.keys(), ["maptiles/world/" + changed])
        self.assertEqual((self.a.MAP_LIVE_FOLDER, self.a.upload_record("x-live")[0].endswith("/.uploaded-x-live.json"),
                          self.a.upload_record("x", True)[0].endswith("/.live-uploaded-x.json")), ("live/", True, True))

    def test_the_boots_allowance_ends_the_uploads(self):
        self.a._live["files"] = self.a.MAP_LIVE_FILES - 1
        self.a.run_live("world", self.policy, self.stop)
        self.assertEqual(self.gcs.keys(), ["maptiles/world/live/over/0/0_0.png"])
        self.assertEqual(self.a._live["files"], self.a.MAP_LIVE_FILES)
        self.assertIn("map upload: this session's limit reached", self.logs)
        self.gcs.requests.clear()
        self.a.run_live("world", self.policy, self.stop)             # and a pass after that sends nothing at all
        self.assertEqual(self.gcs.requests, [])
        self.assertEqual(self.a._live["files"], self.a.MAP_LIVE_FILES)

    def test_a_policy_for_another_world_reaches_no_storage(self):
        other = self.a.parse_map_policy(json.dumps(policy_doc("two")), NOW)
        self.a.run_live("world", other, self.stop)
        self.assertEqual((self.gcs.requests, self.gcs.opened, self.a._live["v"], self.told), ([], 0, 0, []))


# --------------------------------------------------------------------------
# Stop server on the page: the server stops, the map is drawn, the VM goes off
# --------------------------------------------------------------------------

class StopServer(StepCase):
    def setUp(self):
        super().setUp()
        self.events, self.names, self.lives = [], [], []
        self.a.report = lambda applied, phase="idle", seconds=0, error=None, rescan=True: self.events.append(("report", phase, rescan))
        self.a.online_names = lambda: list(self.names)
        self.fail = None

        def compose(*args, timeout=300):
            self.events.append(("compose", args, timeout, os.path.exists(self.a.BUSY)))
            self.composed.append(args)
            if self.fail:
                raise self.fail
            if args[0] == "stop":
                self.status = "exited"
        self.a.compose = compose

        def run(args, timeout=120):
            self.events.append(("run", args))
            self.cmds.append(args)

            class R:
                returncode, stdout, stderr = 0, "", ""
            return R()
        self.a.run = run
        real_stop_live = self.a.stop_live
        self.a.stop_live = lambda: self.events.append(("stop_live",)) or real_stop_live()
        self.a.live_step = lambda applied, attrs, now, starting=False: self.lives.append((now, starting)) or "off"
        job = self.a.run_map
        self.a.run_map = lambda world, policy, stop: self.events.append(("job",)) or job(world, policy, stop)

    def halt(self, at):
        return {"mc-stop": json.dumps({"v": 1, "at": at})}

    def press_stop(self, now=NOW + 20):
        """The first look, then a look that finds a Stop pressed two seconds before it."""
        self.assertFalse(self.step(NOW))
        self.events.clear()
        self.lives.clear()
        return self.step(now, **self.halt(now - 2))

    def powered_off(self):
        return self.cmds.count(["systemctl", "poweroff"])

    def test_a_fresh_stop_stops_the_server_and_leaves_the_vm_on(self):
        self.assertTrue(self.press_stop())                           # True: report now
        self.assertEqual(self.events, [("stop_live",), ("report", "stopping", False),
                                       ("compose", ("stop", "-t", "60"), 120, True)])    # the VM is held on meanwhile
        self.assertFalse(os.path.exists(self.a.BUSY))                # and let go afterwards
        self.assertIs(self.a._mapjob["off"], True)
        self.assertEqual(self.lives, [])                             # no live pass at that look
        self.assertEqual(self.powered_off(), 0)
        self.assertIn("stop asked for on the page: stopping the server; the map is drawn before the VM goes off", self.logs)
        self.assertEqual((self.a.STOP_KEY, self.a.STOP_FRESH), ("mc-stop", 300))

    def test_a_stop_seen_while_docker_restarts_the_server_is_not_lost(self):
        # (review) It used to be noted as seen at that look, and never acted on.
        self.assertFalse(self.step(NOW))
        self.events.clear()
        self.status = "restarting"
        self.assertFalse(self.step(NOW + 20, **self.halt(NOW + 18)))
        self.assertEqual(self.events, [])
        self.status = "running"
        self.assertTrue(self.step(NOW + 40, **self.halt(NOW + 18)))
        self.assertIn(("compose", ("stop", "-t", "60"), 120, True), self.events)
        self.events.clear()
        self.status = "running"                                      # (were it to come back: the same request is not acted on twice)
        self.a._mapjob.update(down=0.0, down_told=False, done=False)
        self.step(NOW + 60, **self.halt(NOW + 18))
        self.assertEqual([e for e in self.events if e[0] == "compose"], [])

    def test_people_online_are_told_and_an_empty_server_is_not(self):
        self.names = ["Steve"]
        self.assertTrue(self.press_stop())
        self.assertEqual([e[0] for e in self.events], ["stop_live", "report", "run", "compose"])
        self.assertEqual(self.events[2], ("run", ["docker", "exec", "mc", "rcon-cli", "say", "The server is stopping."]))

    def test_then_the_map_is_drawn_and_the_vm_switched_off_once(self):
        self.assertTrue(self.press_stop())
        self.assertEqual(self.status, "exited")
        self.events.clear()
        self.assertFalse(self.step(NOW + 40))                        # seen stopped once
        self.assertTrue(self.step(NOW + 60))                         # the end-of-session job, as after an idle stop
        self.running()
        self.assertEqual(self.jobs[0][:2], ("world", self.policy))
        self.assertTrue(os.path.exists(self.a.BUSY))
        self.assertTrue(self.a._mapjob["down_told"])
        for later in (80, 100, 400):                                 # while it draws: the VM stays on
            self.assertFalse(self.step(NOW + later))
        self.assertEqual(self.powered_off(), 0)
        self.finish()
        self.assertFalse(self.step(NOW + 420))
        self.assertEqual(self.cmds[-1], ["systemctl", "poweroff"])
        self.assertIn("the server was stopped from the page and the map is done: powering off", self.logs)
        for later in (440, 460, 480):                                # asked once, not at every look until it happens
            self.assertFalse(self.step(NOW + later))
        self.assertEqual((self.powered_off(), len(self.jobs)), (1, 1))
        self.assertEqual(self.composed, [("stop", "-t", "60")])

    def test_an_idle_stop_never_powers_off_here(self):
        self.start_job()                                             # stopped by itself: mc-autooff's business, as before
        self.finish()
        for later in (60, 80, 100):
            self.assertFalse(self.step(NOW + later))
        self.assertEqual(self.powered_off(), 0)
        self.assertIs(self.a._mapjob["off"], False)

    def test_a_job_out_of_time_is_stopped_before_the_power_goes(self):
        self.assertTrue(self.press_stop())
        self.step(NOW + 40)
        self.assertTrue(self.step(NOW + 60))
        self.running()
        self.assertFalse(self.step(NOW + 60 + self.a.MAP_TOTAL))     # the same caps as after an idle stop
        self.assertTrue(self.jobs[0][2].is_set())
        self.a._mapjob["thread"].join(5)
        self.assertEqual(self.powered_off(), 0)
        self.assertFalse(self.step(NOW + 80 + self.a.MAP_TOTAL))
        self.assertEqual(self.powered_off(), 1)

    def test_the_live_pass_is_stopped_first_both_times(self):
        self.assertTrue(self.press_stop())
        self.assertEqual(self.events[0], ("stop_live",))             # before the server is stopped
        self.events.clear()
        self.step(NOW + 40)
        self.assertTrue(self.step(NOW + 60))
        self.running()
        self.assertEqual(self.events[:2], [("stop_live",), ("job",)])   # and before the full pass begins

    def test_the_idle_stops_job_stops_a_live_pass_too(self):
        self.assertFalse(self.step(NOW))
        self.status = "exited"
        self.events.clear()
        self.assertFalse(self.step(NOW + 20))
        self.assertEqual(self.events, [])
        self.assertTrue(self.step(NOW + 40))
        self.running()
        self.assertEqual(self.events[:2], [("stop_live",), ("job",)])

    def test_a_stop_from_before_this_boot_is_ignored(self):
        attrs = self.halt(NOW - 3)                                   # fresh, but there since before the agent started
        self.assertFalse(self.step(NOW, **attrs))
        for later in (20, 40, 60):
            self.assertFalse(self.step(NOW + later, **attrs))
        self.assertEqual((self.composed, self.a._mapjob["off"]), ([], False))
        self.assertEqual(len(self.lives), 4)                         # the map goes on as if nothing was asked

    def test_the_same_stop_acts_once(self):
        def stays_up(*args, timeout=300):
            self.composed.append(args)                               # (say docker did nothing)
        self.a.compose = stays_up
        self.assertTrue(self.press_stop())
        for later in (40, 60, 80):
            self.assertFalse(self.step(NOW + later, **self.halt(NOW + 18)))
        self.assertEqual(self.composed, [("stop", "-t", "60")])

    def test_a_stale_or_garbage_stop_is_ignored(self):
        self.assertFalse(self.step(NOW))
        look = NOW + 1000
        odd = [self.halt(look - self.a.STOP_FRESH), self.halt(look - 86400), self.halt(1), self.halt(look + 121),
               self.halt(look + 86400), {"mc-stop": "garbage"}, {"mc-stop": ""}, {"mc-stop": "{"}, {"mc-stop": "[]"},
               {"mc-stop": '{"v": 1, "at": "now"}'}, {"mc-stop": '{"v": 2, "at": %d}' % (look - 1)},
               {"mc-stop": json.dumps([look - 1])}, {"mc-stop": '{"v": 1, "at": true}'}, {"mc-stop": '{"v": 1, "at": -1}'},
               {"mc-stop": '{"at": %d}' % (look - 1)}, {"mc-stop": "9" * 400}]
        for attrs in odd:
            self.assertFalse(self.step(look, **attrs), attrs)
        self.assertEqual((self.composed, self.a._mapjob["off"]), ([], False))
        self.assertEqual(len(self.lives), 1 + len(odd))
        self.assertTrue(self.step(look, **self.halt(look - self.a.STOP_FRESH + 1)))    # just inside the five minutes
        self.assertEqual(self.composed, [("stop", "-t", "60")])

    def test_a_stop_from_a_clock_a_little_ahead_still_counts(self):
        self.assertFalse(self.step(NOW))
        self.assertTrue(self.step(NOW + 20, **self.halt(NOW + 20 + 120)))   # the page's clock, up to two minutes ahead
        self.assertEqual(self.composed, [("stop", "-t", "60")])

    def test_a_start_pressed_after_the_stop_wins(self):
        for wake_ago, stop_ago, stopped in ((1, 2, False), (2, 2, False), (3, 2, True), (5000, 2, True)):
            self.a = None
            MapCase.setUp(self)
            StepCase.setUp(self)                                     # a fresh agent each time
            self.setUp_again()
            self.assertFalse(self.step(NOW))
            look = NOW + 20
            attrs = {**self.halt(look - stop_ago), **self.wake(look - wake_ago)}
            self.assertEqual(self.step(look, **attrs), stopped, (wake_ago, stop_ago))
            self.assertEqual(self.composed, [("stop", "-t", "60")] if stopped else [])
            self.assertEqual(self.a._mapjob["off"], stopped)
            self.finish()

    def setUp_again(self):
        self.a.report = lambda applied, phase="idle", seconds=0, error=None, rescan=True: None
        self.a.online_names = lambda: []
        self.a.live_step = lambda applied, attrs, now, starting=False: "off"

    def test_not_during_a_world_switch_nor_before_the_startup_script_has_finished(self):
        self.assertFalse(self.step(NOW))
        self.lives.clear()
        self.a._switching = True
        self.assertFalse(self.step(NOW + 20, **self.halt(NOW + 18)))
        self.a._switching = False
        os.remove(self.a.ARMED)
        self.assertFalse(self.step(NOW + 40, **self.halt(NOW + 38)))
        self.assertEqual((self.composed, self.lives, self.a._mapjob["off"]), ([], [], False))   # no stop, and no live pass either

    def test_a_stop_is_kept_while_docker_gives_no_answer(self):
        self.assertFalse(self.step(NOW))
        self.status = None
        self.assertFalse(self.step(NOW + 20, **self.halt(NOW + 18)))   # not acted on, and not forgotten
        self.assertEqual(self.composed, [])
        self.status = "running"
        self.assertTrue(self.step(NOW + 40, **self.halt(NOW + 18)))
        self.assertEqual(self.composed, [("stop", "-t", "60")])

    def test_a_stop_while_the_server_is_already_down_changes_nothing(self):
        self.start_job()                                             # stopped by itself; its map is being drawn
        self.assertFalse(self.step(NOW + 40, **self.halt(NOW + 38)))
        self.assertEqual((self.composed, self.a._mapjob["off"]), ([], False))
        self.assertFalse(self.jobs[0][2].is_set())                   # the job goes on
        self.finish()
        self.assertFalse(self.step(NOW + 60, **self.halt(NOW + 38)))
        self.assertEqual(self.powered_off(), 0)                      # (the page stops the VM itself then: see test_mappage)

    def test_start_interrupts_the_drawing_and_nothing_is_switched_off(self):
        self.assertTrue(self.press_stop())
        self.step(NOW + 40, **self.halt(NOW + 18))
        self.assertTrue(self.step(NOW + 60, **self.halt(NOW + 18)))
        self.running()
        stop, thread = self.jobs[0][2], self.a._mapjob["thread"]
        attrs = {**self.halt(NOW + 18), **self.wake(NOW + 78)}       # Start, a minute after Stop
        self.assertTrue(self.step(NOW + 80, **attrs))
        self.assertTrue(stop.is_set())
        self.assertFalse(thread.is_alive())
        self.assertIn(["docker", "kill", "mc-map"], self.cmds)
        self.assertEqual(self.composed, [("stop", "-t", "60"), ("up", "-d")])
        self.assertEqual(self.boots, [("world", "load")])
        self.assertIs(self.a._mapjob["off"], False)
        self.assertFalse(os.path.exists(self.a.BUSY))
        self.status = "running"
        for later in (100, 120, 140):
            self.assertFalse(self.step(NOW + later, **attrs))        # the old stop does not act a second time
        self.assertEqual(self.composed, [("stop", "-t", "60"), ("up", "-d")])
        self.status = "exited"                                       # later the server stops by itself: a map, no power off
        self.release.clear()
        self.assertFalse(self.step(NOW + 2000, **attrs))
        self.assertTrue(self.step(NOW + 2020, **attrs))
        self.running()
        self.finish()
        for later in (2040, 2060):
            self.assertFalse(self.step(NOW + later, **attrs))
        self.assertEqual(self.powered_off(), 0)

    def test_start_after_the_map_is_done_but_before_the_power_is_off(self):
        self.assertTrue(self.press_stop())
        self.step(NOW + 40, **self.halt(NOW + 18))
        self.assertTrue(self.step(NOW + 60, **self.halt(NOW + 18)))
        self.running()
        self.finish()
        attrs = {**self.halt(NOW + 18), **self.wake(NOW + 79)}
        self.assertTrue(self.step(NOW + 80, **attrs))                # the look that would have switched off wakes instead
        self.assertEqual((self.powered_off(), self.composed[-1]), (0, ("up", "-d")))
        self.assertIs(self.a._mapjob["off"], False)

    def test_a_start_older_than_the_stop_does_not_wake_the_server(self):
        self.assertTrue(self.press_stop())                           # Stop at NOW + 18
        attrs = {**self.halt(NOW + 18), **self.wake(NOW + 10)}       # a Start from before it, only now seen
        self.assertFalse(self.step(NOW + 40, **attrs))
        self.assertTrue(self.step(NOW + 60, **attrs))
        self.running()
        self.assertEqual(self.composed, [("stop", "-t", "60")])
        self.assertIs(self.a._mapjob["off"], True)

    def test_a_server_seen_running_again_is_not_switched_off(self):
        self.assertTrue(self.press_stop())
        self.assertFalse(self.step(NOW + 40, **self.halt(NOW + 18)))
        self.status = "running"                                      # started again some other way (a world switch, say)
        self.assertFalse(self.step(NOW + 60, **self.halt(NOW + 18)))
        self.assertIs(self.a._mapjob["off"], False)
        self.status = "exited"
        self.assertFalse(self.step(NOW + 80, **self.halt(NOW + 18)))
        self.assertTrue(self.step(NOW + 100, **self.halt(NOW + 18)))
        self.running()
        self.finish()
        for later in (120, 140):
            self.assertFalse(self.step(NOW + later, **self.halt(NOW + 18)))
        self.assertEqual(self.powered_off(), 0)

    def test_a_stop_that_fails_holds_nothing_and_switches_nothing_off(self):
        self.fail = RuntimeError("docker compose stop failed")
        with self.assertRaises(RuntimeError):                        # do_run's loop catches and logs this
            self.press_stop()
        self.assertFalse(os.path.exists(self.a.BUSY))
        self.assertIs(self.a._mapjob["off"], False)
        self.fail = None
        self.assertFalse(self.step(NOW + 40, **self.halt(NOW + 18)))  # and the loop carries on (not tried again by itself)
        self.assertEqual(self.composed, [("stop", "-t", "60")])

    def test_a_live_pass_is_looked_at_while_the_server_runs_and_only_then(self):
        self.assertFalse(self.step(NOW))
        self.assertFalse(self.a.map_step(self.applied, self.attrs, NOW + 20, starting=True))
        self.assertFalse(self.a.map_step(self.applied, self.attrs, NOW + 40, True))
        self.assertEqual(self.lives, [(NOW, False), (NOW + 20, True), (NOW + 40, True)])
        self.lives.clear()
        for status in ("exited", None, "created", "restarting", "paused"):
            self.status = status
            self.step(NOW + 60)
        self.assertEqual(self.lives, [])

    def test_the_first_look_after_the_server_came_back_only_clears_down(self):
        self.start_job()
        self.finish()
        self.status = "running"
        self.assertTrue(self.step(NOW + 100))
        self.assertEqual(self.lives, [])
        self.assertFalse(self.step(NOW + 120))
        self.assertEqual(self.lives, [(NOW + 120, False)])

    def test_the_main_loop_says_whether_the_server_is_still_starting(self):
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts", "mc-agent.py")) as f:
            src = f.read()
        self.assertIn("if map_step(applied, attrs, starting=starting):", src)
        self.assertIn("live_step(applied, attrs, now, starting)", src)

    def test_odd_metadata_never_raises(self):
        for status in ("running", "exited", None):
            self.status = status
            for attrs in ({}, {"mc-stop": ""}, {"mc-stop": "{"}, {"mc-stop": "[]"}, {"mc-stop": "null"}, {"mc-stop": '{"v": 1}'},
                          {"mc-stop": "\x00\xff"}, {"mc-stop": '{"v": 1, "at": 1e99}'}, {"mc-stop": "9" * 400}):
                self.a.map_step(self.applied, attrs, NOW)
        self.assertEqual([c for c in self.composed if c[0] == "stop"], [])


if __name__ == "__main__":
    unittest.main()
