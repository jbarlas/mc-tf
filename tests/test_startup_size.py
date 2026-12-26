"""The VM's startup script is ONE metadata value, and GCE takes at most 262,144 bytes of it.

terraform renders scripts/startup.sh.tftpl with the agent, the auto-off watcher and the map
renderer inside it (vm.tf). Past the limit an apply fails, so this renders it here the way
terraform would and fails well before that. It also runs the lines that unpack the map renderer
(shipped gzipped and base64-encoded to save room) and checks what comes out is the file itself.
"""

import base64
import gzip
import os
import re
import shutil
import subprocess
import tempfile
import unittest

from helpers import ROOT

LIMIT = 262144          # bytes: the most one metadata value may hold
BUDGET = 242000         # fail here, while there is still room to do something about it
ENV_ALLOWANCE = 2000    # the compose `environment:` lines, which depend on the owner's settings
TEMPLATE = os.path.join(ROOT, "scripts", "startup.sh.tftpl")


def read(path, mode="r"):
    with open(path, mode) as f:
        return f.read()


def template_args():
    """The arguments vm.tf gives templatefile() for the startup script, as {name: expression}.
    Parsed from vm.tf, so one added there can't be forgotten here."""
    vm = read(os.path.join(ROOT, "vm.tf"))
    start = vm.index('startup-script = templatefile("${path.module}/scripts/startup.sh.tftpl", {')
    body = vm[vm.index("\n", start) + 1:vm.index("\n    })", start)]
    args = {}
    for line in body.splitlines():
        line = line.strip()
        if not line or line.startswith("//") or line.startswith("#"):
            continue
        name, eq, expr = line.partition("=")
        assert eq, f"vm.tf: can't read this templatefile argument: {line!r}"
        args[name.strip()] = expr.strip()
    return args


def default_of(variable):
    m = re.search(r'variable "%s" \{.*?\n  default\s*=\s*"?([^"\n]*)"?\n' % variable, read(os.path.join(ROOT, "variables.tf")), re.S)
    assert m, f"variables.tf: no default found for {variable}"
    return m.group(1)


def value_of(expr, gz_slack=1.0):
    """What a templatefile argument comes to. gz_slack pads a gzipped value: terraform's gzip
    (Go's) and Python's don't give the same bytes, and Go's comes out a little larger."""
    m = re.fullmatch(r'file\("\$\{path\.module\}/([^"]+)"\)', expr)
    if m:
        return read(os.path.join(ROOT, m.group(1)))
    m = re.fullmatch(r'base64gzip\(file\("\$\{path\.module\}/([^"]+)"\)\)', expr)
    if m:
        packed = base64.b64encode(gzip.compress(read(os.path.join(ROOT, m.group(1)), "rb"), 9)).decode()
        return packed + "A" * int(len(packed) * (gz_slack - 1))
    m = re.fullmatch(r"var\.([a-z_]+)", expr)
    if m:
        return default_of(m.group(1))
    raise AssertionError(f"vm.tf passes {expr!r} to the startup script: teach tests/test_startup_size.py what that is")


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


class Size(unittest.TestCase):
    def test_the_rendered_startup_script_fits_with_room_to_spare(self):
        # terraform's gzip came out 1.06% larger than Python's for the map renderer when this was
        # written (23,736 against 23,488 characters); 3% is allowed for.
        size = len(render(gz_slack=1.03).encode())
        self.assertLess(size, BUDGET, (
            f"\n\nThe VM's startup script would render to about {size:,} bytes. GCE refuses a metadata value over "
            f"{LIMIT:,} bytes, and this test stops at {BUDGET:,} so there is time to act.\n"
            "It is scripts/startup.sh.tftpl plus everything vm.tf puts inside it: scripts/mc-agent.py is by far "
            "the largest part.\nWhat to do: make what is shipped smaller (the map renderer is already gzipped; "
            "the next step is to stop shipping the agent inside the startup script, e.g. as a second metadata "
            "value of its own, or fetched from the bucket), not raise this number."))

    def test_the_parts_are_what_this_test_thinks_they_are(self):
        args = template_args()
        self.assertEqual(args["agent_script"], 'file("${path.module}/scripts/mc-agent.py")')      # plain: the boot needs it
        self.assertEqual(args["map_script_gz"], 'base64gzip(file("${path.module}/scripts/mc-map/mc-map.py"))')
        self.assertNotIn("map_script", args)
        out = render()
        self.assertIn(read(os.path.join(ROOT, "scripts", "mc-agent.py")), out)
        self.assertNotIn(read(os.path.join(ROOT, "scripts", "mc-map", "mc-map.py"))[:2000], out)
        self.assertNotIn("\0", out)
        self.assertLess(BUDGET, LIMIT - 20000)


@unittest.skipUnless(all(shutil.which(c) for c in ("bash", "base64", "gunzip")), "needs bash, base64 and gunzip")
class Unpack(unittest.TestCase):
    """The template's own lines, run for real: what they write is scripts/mc-map/mc-map.py."""

    def lines(self, payload, folder):
        src = read(TEMPLATE)
        a = src.index("if base64 -d <<'MC_MAP_SCRIPT_GZ'")
        block = src[a:src.index("\nfi\n", a) + 4]
        self.assertEqual(block.count("${"), 1)
        return "set -euo pipefail\n" + block.replace("${map_script_gz}", payload).replace("/usr/local/sbin", folder) \
            + "echo BOOT GOES ON\n"

    def run_lines(self, payload, folder):
        return subprocess.run(["bash", "-c", self.lines(payload, folder)], capture_output=True, text=True, timeout=60)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = tmp.name
        self.want = read(os.path.join(ROOT, "scripts", "mc-map", "mc-map.py"), "rb")
        self.payload = base64.b64encode(gzip.compress(self.want, 9)).decode()

    def test_what_is_unpacked_is_the_file_byte_for_byte(self):
        r = self.run_lines(self.payload, self.d)
        self.assertEqual((r.returncode, r.stdout), (0, "BOOT GOES ON\n"), r.stderr)
        self.assertEqual(read(os.path.join(self.d, "mc-map"), "rb"), self.want)
        self.assertEqual(os.stat(os.path.join(self.d, "mc-map")).st_mode & 0o777, 0o644)
        self.assertEqual(os.listdir(self.d), ["mc-map"])
        # Again, over the one from the boot before; and over the empty folder Docker leaves behind
        # when it was asked to mount a script that wasn't there.
        self.assertEqual(self.run_lines(self.payload, self.d).returncode, 0)
        os.remove(os.path.join(self.d, "mc-map"))
        os.mkdir(os.path.join(self.d, "mc-map"))
        self.assertEqual(self.run_lines(self.payload, self.d).returncode, 0)
        self.assertEqual(read(os.path.join(self.d, "mc-map"), "rb"), self.want)

    def test_a_damaged_script_is_loud_and_the_boot_goes_on_without_one(self):
        with open(os.path.join(self.d, "mc-map"), "w") as f:
            f.write("the one from the boot before")
        for bad in (self.payload[:len(self.payload) // 2], "!!! not base64 !!!", "",
                    base64.b64encode(b"not gzip at all").decode(), base64.b64encode(gzip.compress(b"")).decode()):
            r = self.run_lines(bad, self.d)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual([ln for ln in r.stdout.splitlines() if not ln.startswith("ERROR: the map renderer")],
                             ["BOOT GOES ON"], bad[:20])
            self.assertEqual(r.stdout.count("ERROR: the map renderer could not be unpacked"), 1)
            self.assertEqual(os.listdir(self.d), [], bad[:20])       # neither half a script nor a stale one


if __name__ == "__main__":
    unittest.main()
