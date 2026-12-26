"""The VM's metadata: GCE takes at most 262,144 bytes in one value, and 524,288 in all of them.

The startup script (scripts/startup.sh.tftpl) once carried the agent and the map renderer inside
it, and came to within a few KB of the per-value limit. Now each of those is a metadata value of
its own, gzipped and base64-encoded (vm.tf, local.vm_pieces), and the startup script fetches them
from the metadata server at boot and checks each against a sha256 it carries.

vm.tf stops a plan whose values are over GCE's limits (preconditions). This test renders the same
values here, the way terraform would, and fails much earlier, while there is room to act. It also
runs the template's own lines that fetch, unpack and check the pieces, against a stand-in for the
metadata server, for the good case and for every way a piece can be missing or damaged.
"""

import base64
import gzip
import hashlib
import os
import re
import shutil
import stat
import subprocess
import tempfile
import unittest

from helpers import ROOT

LIMIT = 262144          # bytes: the most one metadata value may hold (GCE)
TOTAL_LIMIT = 524288    # bytes: all keys and values together (GCE)
TF_TOTAL = 393216       # vm.tf's own stop for what terraform writes: the rest is the start page's
KEY_BUDGET = 200000     # this test's early warning, per value
TOTAL_BUDGET = 300000   # and for everything terraform writes
ENV_ALLOWANCE = 2000    # the compose `environment:` lines, which depend on the owner's settings
SMALL_KEYS = 8000       # mc-defaults (grows with the allowlist), mc-chat, mc-map-live, the flags, and the keys' names
GZ_SLACK = 1.03         # terraform's gzip (Go's) came out ~1% larger than Python's; 3% is allowed for
TEMPLATE = os.path.join(ROOT, "scripts", "startup.sh.tftpl")
PIECES = {"mc-agent-py": "scripts/mc-agent.py", "mc-map-py": "scripts/mc-map/mc-map.py"}


def read(path, mode="r"):
    with open(path, mode) as f:
        return f.read()


def block(text, start, end="\n  })"):
    """The lines after the one holding `start`, up to `end`, as {name: expression}."""
    a = text.index(start)
    body = text[text.index("\n", a) + 1:text.index(end, a)]
    out = {}
    for line in body.splitlines():
        line = line.strip()
        if not line or line.startswith("//") or line.startswith("#"):
            continue
        name, eq, expr = line.partition("=")
        assert eq, f"vm.tf: can't read this line: {line!r}"
        out[name.strip()] = expr.strip()
    return out


def template_args():
    """The arguments vm.tf gives templatefile() for the startup script, as {name: expression}.
    Parsed from vm.tf, so one added there can't be forgotten here."""
    return block(read(os.path.join(ROOT, "vm.tf")),
                 'startup-script = templatefile("${path.module}/scripts/startup.sh.tftpl", {', "\n    })")


def pieces():
    """vm.tf's local.vm_pieces: {metadata key: expression}."""
    return block(read(os.path.join(ROOT, "vm.tf")), "  vm_pieces = {", "\n  }\n")


def default_of(variable):
    m = re.search(r'variable "%s" \{.*?\n  default\s*=\s*"?([^"\n]*)"?\n' % variable, read(os.path.join(ROOT, "variables.tf")), re.S)
    assert m, f"variables.tf: no default found for {variable}"
    return m.group(1)


def value_of(expr, gz_slack=1.0):
    """What a terraform expression of the few kinds used here comes to. gz_slack pads a gzipped value:
    terraform's gzip (Go's) and Python's don't give the same bytes, and Go's comes out a little larger."""
    m = re.fullmatch(r'file\("\$\{path\.module\}/([^"]+)"\)', expr)
    if m:
        return read(os.path.join(ROOT, m.group(1)))
    m = re.fullmatch(r'filesha256\("\$\{path\.module\}/([^"]+)"\)', expr)
    if m:
        return hashlib.sha256(read(os.path.join(ROOT, m.group(1)), "rb")).hexdigest()
    m = re.fullmatch(r'base64gzip\(file\("\$\{path\.module\}/([^"]+)"\)\)', expr)
    if m:
        packed = base64.b64encode(gzip.compress(read(os.path.join(ROOT, m.group(1)), "rb"), 9)).decode()
        return packed + "A" * int(len(packed) * (gz_slack - 1))
    m = re.fullmatch(r"var\.([a-z_]+)", expr)
    if m:
        return default_of(m.group(1))
    raise AssertionError(f"vm.tf uses {expr!r}: teach tests/test_startup_size.py what that is")


def render(gz_slack=1.0):
    """The startup script as terraform's templatefile() would make it (as near as matters for its size)."""
    args = template_args()
    src = read(TEMPLATE)
    # The one loop: the compose file's environment lines.
    loop = re.search(r"%\{ for k, v in mc_env ~\}\n.*?%\{ endfor ~\}\n", src, re.S)
    assert loop and args.pop("mc_env", None) == "local.mc_env", "the mc_env loop isn't where this test expects it"
    src = src[:loop.start()] + "\0ENV\0" + src[loop.end():]
    values = {name: value_of(expr, gz_slack) for name, expr in args.items()}
    used = set()

    def sub(m):
        if m.group(0) == "$${":
            return "${"
        if m.group(0) == "%%{":
            return "%{"
        name = m.group(1)
        assert name in values, f"the template uses ${{{name}}}, which vm.tf doesn't pass (or this test can't work out)"
        used.add(name)
        return values[name]
    out = re.sub(r"\$\$\{|%%\{|\$\{([^}]*)\}", sub, src)
    assert not re.search(r"(?<!%)%\{", src), "a template directive this test doesn't know"
    assert used == set(values), f"vm.tf passes values the template never uses: {sorted(set(values) - used)}"
    return out.replace("\0ENV\0", "x" * ENV_ALLOWANCE)


def sizes(gz_slack=GZ_SLACK):
    """{metadata key: bytes} for the big values terraform writes."""
    out = {"startup-script": len(render(gz_slack).encode()),
           "shutdown-script": len(read(os.path.join(ROOT, "scripts", "shutdown.sh"), "rb"))}
    out.update({k: len(value_of(e, gz_slack)) for k, e in pieces().items()})
    return out


class Size(unittest.TestCase):
    def test_every_value_fits_with_room_to_spare(self):
        for key, size in sizes().items():
            self.assertLess(size, KEY_BUDGET, (
                f"\n\nThe VM metadata value {key} would be about {size:,} bytes. GCE refuses one over {LIMIT:,} "
                f"(vm.tf stops the plan there); this test stops at {KEY_BUDGET:,} so there is time to act.\n"
                "What to do: make it smaller, or ship part of it as another key of its own (local.vm_pieces in "
                "vm.tf, fetched and checked by the startup script), not raise this number."))

    def test_all_of_them_together_leave_room_for_the_pages_keys(self):
        total = sum(sizes().values()) + SMALL_KEYS
        self.assertLess(total, TOTAL_BUDGET, (
            f"\n\nThe VM metadata terraform writes would come to about {total:,} bytes. vm.tf stops a plan over "
            f"{TF_TOTAL:,} (GCE takes {TOTAL_LIMIT:,} in all, and the start page writes keys too); this test "
            f"stops at {TOTAL_BUDGET:,}."))
        self.assertLess(TOTAL_BUDGET, TF_TOTAL)
        self.assertLess(KEY_BUDGET, LIMIT)

    def test_the_plan_stops_at_gces_limits(self):
        vm = read(os.path.join(ROOT, "vm.tf"))
        self.assertIn(f"metadata_value_limit      = {LIMIT}\n", vm)
        self.assertIn(f"metadata_terraform_budget = {TF_TOTAL}\n", vm)
        self.assertLessEqual(TF_TOTAL, TOTAL_LIMIT - 100000)
        self.assertEqual(vm.count("    precondition {"), 2)
        self.assertIn("condition     = alltrue([for k, n in local.vm_metadata_bytes : n <= local.metadata_value_limit])", vm)
        self.assertIn("condition     = local.vm_metadata_total <= local.metadata_terraform_budget", vm)
        # Every value is counted: the instance's metadata is exactly the local the sizes are taken of.
        self.assertEqual(vm.count("metadata = local.vm_metadata\n"), 1)
        self.assertIn("vm_metadata_bytes = { for k, v in local.vm_metadata : k => floor(length(base64encode(v)) * 3 / 4) }", vm)
        self.assertIn("}, local.vm_pieces, local.chat_vm_metadata)", vm)

    def test_bytes_not_characters(self):
        # vm.tf's byte count: 3/4 of the base64 length, never less than the bytes, at most 2 more.
        for s in ("", "a", "ab", "abc", "é", "—" * 7, read(TEMPLATE)):
            n = len(s.encode())
            counted = (len(base64.b64encode(s.encode())) * 3) // 4
            self.assertTrue(n <= counted <= n + 2, (s[:10], n, counted))


class Parts(unittest.TestCase):
    def test_the_pieces_are_what_this_test_thinks_they_are(self):
        self.assertEqual(pieces(), {k: f'base64gzip(file("${{path.module}}/{p}"))' for k, p in PIECES.items()})
        args = template_args()
        # The script carries the sha256 of the very files the pieces are made of.
        self.assertEqual(args["agent_sha256"], f'filesha256("${{path.module}}/{PIECES["mc-agent-py"]}")')
        self.assertEqual(args["map_sha256"], f'filesha256("${{path.module}}/{PIECES["mc-map-py"]}")')
        for gone in ("agent_script", "map_script", "map_script_gz"):
            self.assertNotIn(gone, args)

    def test_the_script_no_longer_carries_them(self):
        out = render()
        self.assertNotIn(read(os.path.join(ROOT, "scripts", "mc-agent.py"))[:3000], out)
        self.assertNotIn(read(os.path.join(ROOT, "scripts", "mc-map", "mc-map.py"))[:3000], out)
        self.assertNotIn(value_of(pieces()["mc-map-py"])[:200], out)
        self.assertNotIn("\0", out)
        for key, sha in (("mc-agent-py", "agent_sha256"), ("mc-map-py", "map_sha256")):
            want = value_of(template_args()[sha])
            self.assertEqual(out.count(want), 1)
            self.assertEqual(read(TEMPLATE).count(f"fetch_piece {key} '${{{sha}}}' "), 1)

    def test_the_agent_is_in_place_before_anything_runs_it(self):
        src = read(TEMPLATE)
        got = src.index("mv -f /usr/local/sbin/mc-agent.new /usr/local/sbin/mc-agent")
        first_use = min(src.index(s) for s in ("/usr/local/sbin/mc-agent mark", "/usr/local/sbin/mc-agent render",
                                                "systemctl start mc-agent"))
        self.assertLess(src.index("rm -f /run/mc-autooff.armed"), got)   # auto-off is watching first
        self.assertLess(src.index("systemctl restart mc-autooff"), got)
        self.assertLess(got, first_use)

    def test_the_page_cannot_write_them(self):
        main = read(os.path.join(ROOT, "functions", "main.py"))
        for key in PIECES:
            self.assertNotIn(f'"{key}"', main)


def stub(folder, name, body):
    path = os.path.join(folder, name)
    with open(path, "w") as f:
        f.write("#!/bin/sh\n" + body)
    os.chmod(path, 0o755)


@unittest.skipUnless(all(shutil.which(c) for c in ("bash", "base64", "gunzip", "sha256sum", "curl")),
                     "needs bash, base64, gunzip, sha256sum and curl")
class Fetch(unittest.TestCase):
    """The template's own lines, run for real, against a stand-in metadata server (a `curl` that
    serves files from a folder), with /usr/local/sbin moved to a temporary folder."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.sbin = os.path.join(tmp.name, "sbin")
        self.md = os.path.join(tmp.name, "md")
        self.bin = os.path.join(tmp.name, "bin")
        self.calls = os.path.join(tmp.name, "calls")
        for d in (self.sbin, self.md, self.bin):
            os.mkdir(d)
        self.agent = read(os.path.join(ROOT, PIECES["mc-agent-py"]), "rb")
        self.map = read(os.path.join(ROOT, PIECES["mc-map-py"]), "rb")
        self.serve("mc-agent-py", self.pack(self.agent))
        self.serve("mc-map-py", self.pack(self.map))
        # curl: the last argument is the URL; a key that isn't there is a 404 (-f: exit 22).
        # A file named KEY.cut is sent and then the transfer fails part way (exit 18).
        stub(self.bin, "curl", f'for a; do url=$a; done\n'
                               f'echo "curl $url" >> "{self.calls}"\n'
                               f'case "$url" in http://169.254.169.254/computeMetadata/v1/instance/attributes/*) ;; *) exit 6 ;; esac\n'
                               f'f="{self.md}/${{url##*/}}"\n'
                               f'if [ -f "$f.cut" ]; then cat "$f.cut"; exit 18; fi\n'
                               f'[ -f "$f" ] || exit 22\ncat "$f"\n')
        for name in ("systemctl", "docker"):
            stub(self.bin, name, f'echo "{name} $*" >> "{self.calls}"\n')

    @staticmethod
    def pack(data):
        return base64.b64encode(gzip.compress(data, 9)).decode()

    def serve(self, key, text, cut=False):
        for suffix in ("", ".cut"):
            if os.path.exists(os.path.join(self.md, key + suffix)):
                os.remove(os.path.join(self.md, key + suffix))
        if text is not None:
            with open(os.path.join(self.md, key + (".cut" if cut else "")), "w") as f:
                f.write(text)

    def lines(self):
        src = read(TEMPLATE)
        a = src.index("# >>> pieces")
        part = src[a:src.index("# <<< pieces", a)]
        self.assertEqual(sorted(re.findall(r"\$\{([^}]*)\}", part)), ["agent_sha256", "map_sha256"])
        part = (part.replace("${agent_sha256}", hashlib.sha256(self.agent).hexdigest())
                    .replace("${map_sha256}", hashlib.sha256(self.map).hexdigest())
                    .replace("/usr/local/sbin", self.sbin))
        return "set -euo pipefail\n" + part + "echo BOOT GOES ON\n"

    def run_lines(self):
        if os.path.exists(self.calls):
            os.remove(self.calls)
        env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ["PATH"])
        return subprocess.run(["bash", "-c", self.lines()], capture_output=True, text=True, timeout=60, env=env)

    def called(self):
        return read(self.calls).splitlines() if os.path.exists(self.calls) else []

    def mode(self, name):
        return stat.S_IMODE(os.stat(os.path.join(self.sbin, name)).st_mode)

    def bad_ones(self, good):
        """Every way a piece can come wrong: (what, served text or None, cut short in transit)."""
        packed = self.pack(good)
        return [("missing", None, False),
                ("empty", "", False),
                ("half of it", packed[:len(packed) // 2], False),
                ("cut short in transit", packed, True),
                ("not base64", "!!! not base64 !!!", False),
                ("not gzip", base64.b64encode(b"not gzip at all").decode(), False),
                ("gzip of nothing", self.pack(b""), False),
                ("another version", self.pack(good + b"\n# one more line\n"), False)]

    def test_both_pieces_are_put_in_place_byte_for_byte(self):
        r = self.run_lines()
        self.assertEqual((r.returncode, r.stdout), (0, "BOOT GOES ON\n"), r.stderr)
        self.assertEqual(read(os.path.join(self.sbin, "mc-agent"), "rb"), self.agent)
        self.assertEqual(read(os.path.join(self.sbin, "mc-map"), "rb"), self.map)
        self.assertEqual((self.mode("mc-agent"), self.mode("mc-map")), (0o755, 0o644))
        self.assertEqual(sorted(os.listdir(self.sbin)), ["mc-agent", "mc-map"])
        self.assertEqual([c for c in self.called() if not c.startswith("curl ")], [])
        # Again, over the ones from the boot before; and over the empty folder Docker leaves behind
        # when it was asked to mount a script that wasn't there.
        self.assertEqual(self.run_lines().returncode, 0)
        os.remove(os.path.join(self.sbin, "mc-map"))
        os.mkdir(os.path.join(self.sbin, "mc-map"))
        r = self.run_lines()
        self.assertEqual((r.returncode, r.stdout), (0, "BOOT GOES ON\n"), r.stderr)
        self.assertEqual(read(os.path.join(self.sbin, "mc-map"), "rb"), self.map)

    def test_a_bad_map_renderer_is_loud_and_the_boot_goes_on_without_one(self):
        for what, text, cut in self.bad_ones(self.map):
            with open(os.path.join(self.sbin, "mc-map"), "w") as f:
                f.write("the one from the boot before")
            self.serve("mc-map-py", text, cut)
            r = self.run_lines()
            self.assertEqual(r.returncode, 0, (what, r.stderr))
            self.assertEqual(r.stdout.count("ERROR: the map renderer could not be unpacked"), 1, what)
            self.assertEqual(r.stdout.splitlines()[-1], "BOOT GOES ON", what)
            self.assertIn("ERROR: metadata key mc-map-py ", r.stdout, what)
            self.assertEqual(os.listdir(self.sbin), ["mc-agent"], what)   # neither half a script nor a stale one
            self.assertEqual(read(os.path.join(self.sbin, "mc-agent"), "rb"), self.agent, what)

    def test_a_bad_agent_stops_the_boot_before_the_server_with_one_clear_line(self):
        for what, text, cut in self.bad_ones(self.agent):
            with open(os.path.join(self.sbin, "mc-agent"), "w") as f:
                f.write("the one from the boot before")
            self.serve("mc-agent-py", text, cut)
            r = self.run_lines()
            self.assertEqual(r.returncode, 1, what)
            self.assertNotIn("BOOT GOES ON", r.stdout, what)
            self.assertIn("ERROR: metadata key mc-agent-py ", r.stdout, what)
            self.assertEqual(r.stdout.count("ERROR: the settings agent (metadata key mc-agent-py) is missing or damaged: "
                                            "the server is NOT started this boot"), 1, what)
            self.assertEqual(os.listdir(self.sbin), [], what)   # no agent at all: not half of one, not a stale one
            calls = [c for c in self.called() if not c.startswith("curl ")]
            self.assertEqual(calls, ["systemctl stop mc-agent", "docker stop -t 60 mc"], what)
            if what in ("gzip of nothing", "another version"):     # well formed, but not this file
                self.assertIn(f"expects {hashlib.sha256(self.agent).hexdigest()}", r.stdout)
        self.assertNotIn("mc-map-py", "\n".join(self.called()))   # stopped before it even fetched the map

    def test_it_asks_the_metadata_server_and_nothing_else(self):
        self.run_lines()
        urls = [c.split()[1] for c in self.called() if c.startswith("curl ")]
        base = "http://169.254.169.254/computeMetadata/v1/instance/attributes/"
        self.assertEqual(urls, [base + "mc-agent-py", base + "mc-map-py"])
        part = read(TEMPLATE)
        self.assertIn("-H 'Metadata-Flavor: Google'", part)


if __name__ == "__main__":
    unittest.main()
