#!/usr/bin/env python3
"""Vendor BlueMap's web app (the map viewer) into functions/map/.

The page function serves the viewer's code from its own source, never from
the map bucket: the bucket is written by the VM, which the page doesn't trust
with script. This script reproduces functions/map/ from the official release:

    python3 scripts/vendor-bluemap.py            # download, verify, unpack
    python3 scripts/vendor-bluemap.py --check    # only compare with SHA256SUMS
    python3 scripts/vendor-bluemap.py --upstream # CI: compare with the release itself

--check alone would pass a change that edits a vendored file and SHA256SUMS
together, since both are in this repo. --upstream downloads the release again,
checks it against the pins (ZIP_SHA256 here, bluemap_cli_sha256 in
variables.tf), and requires functions/map/ to hold exactly the allowlisted
files of that zip, byte for byte, plus the few files of our own (OURS).

It downloads bluemap-<VERSION>-webapp.zip from BlueMap's GitHub release,
checks its SHA-256 against the pin below, and copies an allowlist of files
byte-for-byte. Left out on purpose:
  * assets/steve.png   a Minecraft player skin (no Mojang assets in this repo;
                       it's only the fallback head for live player markers,
                       which this map doesn't have)
  * index.html         replaced by our own shell (functions/map/index.html)
  * sql.php, *.map, the web manifest: not used

To upgrade: change VERSION and ZIP_SHA256 here and bluemap_version /
bluemap_cli_sha256 in variables.tf (tests check they agree), run this script,
and update the asset names in functions/map/index.html.
"""

import hashlib
import io
import os
import re
import shutil
import sys
import urllib.request
import zipfile

VERSION = "5.31"
ZIP_SHA256 = "c4af454d429fec1acd881d9c4ce5222c16c723735c7d4a901359ffdd0a9586a1"
URL = f"https://github.com/BlueMap-Minecraft/BlueMap/releases/download/v{VERSION}/bluemap-{VERSION}-webapp.zip"

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEST = os.path.join(ROOT, "functions", "map")
KEEP = re.compile(r"(assets/[A-Za-z0-9_-]+\.(js|css|ttf|png|svg)|lang/[A-Za-z0-9_-]+\.conf)\Z")
SKIP = {"assets/steve.png"}
OURS = {"index.html", "shell.js", "shell.css", "CREDITS.md", "LICENSE-BlueMap.txt", "SHA256SUMS", "VERSION"}
MAX_ZIP = 20_000_000
MAX_JAR = 50_000_000


def wanted(name):
    return bool(KEEP.fullmatch(name)) and name not in SKIP


def sums(dest=DEST):
    out = []
    for root, _, names in os.walk(dest):
        for n in names:
            rel = os.path.relpath(os.path.join(root, n), dest).replace(os.sep, "/")
            if rel in OURS:
                continue
            with open(os.path.join(root, n), "rb") as f:
                out.append((rel, hashlib.sha256(f.read()).hexdigest()))
    return sorted(out)


def read_sums(dest=DEST):
    with open(os.path.join(dest, "SHA256SUMS")) as f:
        return sorted((line.split("  ", 1)[1].strip(), line.split("  ", 1)[0]) for line in f if line.strip())


def check(dest=DEST):
    have, want = sums(dest), read_sums(dest)
    if have != want:
        sys.exit("functions/map differs from SHA256SUMS: re-run scripts/vendor-bluemap.py")
    print(f"ok: {len(have)} files match SHA256SUMS")


def download(url, limit, sha256):
    with urllib.request.urlopen(url, timeout=120) as r:
        data = r.read(limit + 1)
    if len(data) > limit or hashlib.sha256(data).hexdigest() != sha256:
        sys.exit(f"{url} doesn't match the pinned SHA-256")
    return data


def tf_default(name):
    """The default of a variable in variables.tf (for the CLI pin, which lives there)."""
    with open(os.path.join(ROOT, "variables.tf")) as f:
        m = re.search(r'variable "%s" \{.*?\n  default\s*=\s*"([^"]*)"' % re.escape(name), f.read(), re.S)
    if not m:
        sys.exit(f"variables.tf: no default for {name}")
    return m.group(1)


def upstream(dest=DEST):
    """functions/map/ and the CLI pin against what BlueMap's release really contains."""
    check(dest)
    data = download(URL, MAX_ZIP, ZIP_SHA256)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        want = sorted((i.filename, hashlib.sha256(z.read(i)).hexdigest())
                      for i in z.infolist() if not i.is_dir() and wanted(i.filename))
    if sums(dest) != want:
        sys.exit("functions/map differs from the pinned BlueMap release")
    with open(os.path.join(dest, "VERSION")) as f:
        if f.read().strip() != VERSION or tf_default("bluemap_version") != VERSION:
            sys.exit("VERSION, functions/map/VERSION and bluemap_version disagree")
    cli = f"https://github.com/BlueMap-Minecraft/BlueMap/releases/download/v{VERSION}/bluemap-{VERSION}-cli.jar"
    download(cli, MAX_JAR, tf_default("bluemap_cli_sha256"))
    print(f"ok: {len(want)} vendored files and the CLI pin match BlueMap {VERSION} as released")


def vendor(dest=DEST):
    data = download(URL, MAX_ZIP, ZIP_SHA256)
    for sub in ("assets", "lang"):
        shutil.rmtree(os.path.join(dest, sub), ignore_errors=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            if info.is_dir() or not wanted(info.filename):
                continue
            path = os.path.join(dest, *info.filename.split("/"))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(z.read(info))
    with open(os.path.join(dest, "SHA256SUMS"), "w") as f:
        f.writelines(f"{digest}  {rel}\n" for rel, digest in sums(dest))
    with open(os.path.join(dest, "VERSION"), "w") as f:
        f.write(VERSION + "\n")
    print(f"vendored BlueMap {VERSION} web app: {len(sums(dest))} files")


if __name__ == "__main__":
    if "--upstream" in sys.argv[1:]:
        upstream()
    elif "--check" in sys.argv[1:]:
        check()
    else:
        vendor()
