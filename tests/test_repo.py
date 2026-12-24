"""Repository hygiene: no leftover merge-conflict markers in any tracked text file."""

import os
import re
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Built from pieces so this file doesn't contain the markers it looks for.
L, M, R, B = "<" * 7, "=" * 7, ">" * 7, "|" * 7
MARKER = re.compile(rf"^(?:{L}(?: |$)|{M}\s*$|{R}(?: |$)|{re.escape(B)}(?: |$))", re.M)
SKIP_DIRS = {".git", ".terraform", ".worktrees", ".build", "node_modules", "__pycache__"}


def tracked_files():
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True, timeout=30).stdout
        return [p for p in out.decode().split("\0") if p]
    except (OSError, subprocess.SubprocessError):  # not a git checkout: walk the tree instead
        files = []
        for top, dirs, names in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            files += [os.path.relpath(os.path.join(top, n), ROOT) for n in names]
        return files


def conflict_markers(paths):
    """[(path, line number, line)] for every conflict-marker line in text files."""
    found = []
    for rel in paths:
        path = os.path.join(ROOT, rel)
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError:
            continue
        if b"\0" in data[:8192]:
            continue  # binary (images and such)
        text = data.decode("utf-8", "replace")
        for m in MARKER.finditer(text):
            line = text.count("\n", 0, m.start()) + 1
            found.append((rel, line, text.splitlines()[line - 1][:60]))
    return found


class ConflictMarkers(unittest.TestCase):
    def test_no_conflict_markers(self):
        found = conflict_markers(tracked_files())
        self.assertEqual(found, [], "leftover merge-conflict markers:\n" +
                         "\n".join(f"  {p}:{n}: {s}" for p, n, s in found))

    def test_the_check_catches_each_marker(self):
        import tempfile
        with tempfile.TemporaryDirectory(dir=ROOT) as d:
            rel = os.path.relpath(os.path.join(d, "x.css"), ROOT)
            for marker in (f"{L} HEAD", M, f"{R} abc123 (msg)", f"{B} base"):
                with open(os.path.join(ROOT, rel), "w") as f:
                    f.write(f"a {{}}\n{marker}\nb {{}}\n")
                self.assertEqual([(p, n) for p, n, _ in conflict_markers([rel])], [(rel, 2)], marker)
            with open(os.path.join(ROOT, rel), "w") as f:  # not markers: rule lines and inline runs
                f.write(f"/* {M}{M} themed {M}{M} */\n{M}{M}\nx {L} y\n")
            self.assertEqual(conflict_markers([rel]), [])


if __name__ == "__main__":
    unittest.main()
