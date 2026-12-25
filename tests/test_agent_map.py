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
        self.a.map_image = lambda: "mc-map:0123456789abcdef"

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
        self.a.map_image = lambda: None
        self.assertFalse(self.a.draw_map("world", self.out, self.stop))
        self.a.map_image = lambda: "mc-map:0123456789abcdef"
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


class Step(MapCase):
    """map_step: what the main loop does about the map, one look at a time."""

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


if __name__ == "__main__":
    unittest.main()
