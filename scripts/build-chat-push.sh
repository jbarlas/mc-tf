#!/usr/bin/env bash
# Build functions/static/chatpush/firebase.js, the part of the Firebase JS SDK the web chat
# uses to read the chat live (functions/static/chat-push.js loads it, and only when a chat
# can be read).
#
#   scripts/build-chat-push.sh           # rebuild the file, its licence and SHA256SUMS
#   scripts/build-chat-push.sh --check   # rebuild somewhere else and fail unless it is
#                                        # byte for byte the committed file (CI runs this)
#
# What goes in, all of it pinned:
#   - scripts/chatpush/package.json: firebase (Apache-2.0) and esbuild, each at one exact version.
#   - scripts/chatpush/package-lock.json: every package they pull in, with the hash of its
#     tarball. `npm ci` installs exactly that list and refuses a tarball whose hash differs.
#   - scripts/chatpush/APACHE-2.0.txt: the licence text that goes next to the bundle.
#   - scripts/chatpush/entry.js: the handful of SDK functions that are kept. The rest is
#     dropped by the bundler (no analytics, no storage on the device, no pop-up sign-in).
# No install scripts run (--ignore-scripts). Nothing prebuilt is downloaded into the repo:
# firebase.js is only ever the output of this script, and --check proves it.
#
# Needs: node 20 or newer, npm. To move to a newer SDK: change the version in package.json,
# run `npm install --package-lock-only --ignore-scripts` in scripts/chatpush, run this, look at
# the size it prints, run the tests and commit the lock file with the new bundle.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$ROOT/scripts/chatpush"
DEST="$ROOT/functions/static/chatpush"
CHECK=0
[ "${1:-}" = "--check" ] && CHECK=1

sha256() { if command -v sha256sum >/dev/null; then sha256sum "$1" | cut -d' ' -f1; else shasum -a 256 "$1" | cut -d' ' -f1; fi; }

mkdir -p "$ROOT/.build"
WORK="$(mktemp -d "$ROOT/.build/chatpush.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
cp "$SRC/package.json" "$SRC/package-lock.json" "$SRC/entry.js" "$WORK/"
mkdir -p "$WORK/out"

cd "$WORK"
npm ci --ignore-scripts --no-audit --no-fund --loglevel=error
FIREBASE_VERSION="$(node -p 'require("./node_modules/firebase/package.json").version')"
ESBUILD_VERSION="$(node -p 'require("./node_modules/esbuild/package.json").version')"
echo "firebase $FIREBASE_VERSION, esbuild $ESBUILD_VERSION"
# The bundler's own program is a package of its own, one per kind of computer, in the lock
# file like the rest; it is run directly because install scripts are off.
ESBUILD="$(node -p 'require.resolve("@esbuild/" + process.platform + "-" + process.arch + "/bin/esbuild")')"

# One plain script (no modules, no loader), every name on one global. --legal-comments=none:
# the licences travel as their own file next to the bundle, not as comments inside it.
# The --define lines make the SDK see a browser with no storage at all: its usage "heartbeat"
# (which would otherwise write to IndexedDB) and every remember-me path are compiled out, so
# nothing of the chat or the sign-in can be left on the device. tests/test_chat_page.py checks
# that the words are gone from the file.
"$ESBUILD" entry.js --bundle --format=iife --global-name=FirebaseChat --platform=browser --target=es2020 \
  --minify --legal-comments=none --charset=ascii --log-level=warning \
  --define:indexedDB=undefined --define:self.indexedDB=undefined --define:window.indexedDB=undefined \
  --define:localStorage=undefined --define:window.localStorage=undefined \
  --define:sessionStorage=undefined --define:window.sessionStorage=undefined \
  --banner:js="/* Firebase JS SDK $FIREBASE_VERSION (app, auth, firestore; only what the chat uses). Licences: LICENSE-firebase.txt next to this file. Built by scripts/build-chat-push.sh; do not edit. */" \
  --metafile=out/meta.json --outfile=out/firebase.js

BUILT="$WORK/out/firebase.js"
[ -s "$BUILT" ] || { echo "no output" >&2; exit 1; }

# The licence file: Apache-2.0 for Firebase's own packages (they ship no licence file, so the
# standard text is kept in scripts/chatpush), then the licence of every other package that
# ended up in the bundle. A package this list doesn't know stops the build.
OTHERS="idb re2js tslib"
PACKAGES="$(node -e '
  const out = Object.values(require("./out/meta.json").outputs)[0].inputs, seen = new Set();
  for (const [file, part] of Object.entries(out)) {
    const m = /^node_modules\/((?:@[^/]+\/)?[^/]+)\//.exec(file);
    if (m && part.bytesInOutput > 0) seen.add(m[1]);
  }
  console.log([...seen].sort().join(" "));')"
LICENSE="$WORK/out/LICENSE-firebase.txt"
{
  echo "firebase.js in this folder is built by scripts/build-chat-push.sh from these npm packages:"
  for p in $PACKAGES; do echo "  $p $(node -p "require('./node_modules/$p/package.json').version") ($(node -p "require('./node_modules/$p/package.json').license"))"; done
  echo
  echo "The firebase and @firebase packages: Copyright Google LLC, under the Apache License 2.0:"
  echo
  cat "$SRC/APACHE-2.0.txt"
  for p in $OTHERS; do
    echo; echo "================ $p ================"; echo
    cat "node_modules/$p/$(cd "node_modules/$p" && ls | grep -i -m1 '^licen[sc]e')"
  done
} > "$LICENSE"
for p in $PACKAGES; do
  case "$p" in firebase|@firebase/*) ;; *) case " $OTHERS " in *" $p "*) ;; *) echo "the bundle now contains $p: add its licence to OTHERS" >&2; exit 1 ;; esac ;; esac
done
SUM="$(sha256 "$BUILT")"
echo "built firebase.js: $(wc -c < "$BUILT" | tr -d ' ') bytes ($(gzip -9 -c "$BUILT" | wc -c | tr -d ' ') gzipped), sha256 $SUM"

if [ "$CHECK" = 1 ]; then
  WANT="$(sha256 "$DEST/firebase.js")"
  LISTED="$(awk '$2 == "firebase.js" { print $1 }' "$DEST/SHA256SUMS")"
  [ "$SUM" = "$WANT" ] || { echo "MISMATCH: the committed firebase.js ($WANT) is not what the pinned packages build" >&2; exit 1; }
  [ "$SUM" = "$LISTED" ] || { echo "MISMATCH: SHA256SUMS lists $LISTED" >&2; exit 1; }
  cmp -s "$LICENSE" "$DEST/LICENSE-firebase.txt" || { echo "MISMATCH: LICENSE-firebase.txt is not what this build writes" >&2; exit 1; }
  echo "ok: the committed file is this build"
  exit 0
fi

mkdir -p "$DEST"
cp "$BUILT" "$DEST/firebase.js"
cp "$LICENSE" "$DEST/LICENSE-firebase.txt"
printf '%s  firebase.js\n%s  LICENSE-firebase.txt\n' "$SUM" "$(sha256 "$DEST/LICENSE-firebase.txt")" > "$DEST/SHA256SUMS"
echo "wrote $DEST/firebase.js"
