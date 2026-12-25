#!/usr/bin/env bash
# Write tests/seedmap_golden.json: reference answers from a NATIVE build of cubiomes (the commit
# pinned in scripts/build-seedmap-wasm.sh) and scripts/seedmap/seedmap.c. tests/test_seedmap.py
# then asks the WebAssembly build the same questions and expects the same answers.
#
# The native compiler is the gcc inside the same pinned image the WebAssembly build uses (so this
# works on any machine with docker), or this machine's own with GOLDEN_CC=cc. Compiling and running
# happen with no network. Run it again only after changing the cubiomes pin or seedmap.c.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
pin() { sed -n "s/^$1=\"\([^\"]*\)\".*/\1/p" "$ROOT/scripts/build-seedmap-wasm.sh"; }
COMMIT="$(pin CUBIOMES_COMMIT)"; REPO="$(pin CUBIOMES_REPO)"
case "$(uname -m)" in x86_64|amd64) IMAGE="$(pin EMSDK_AMD64)" ;; *) IMAGE="$(pin EMSDK_ARM64)" ;; esac
[ -n "$COMMIT" ] && [ -n "$REPO" ] && [ -n "$IMAGE" ]
mkdir -p "$ROOT/.build"
WORK="$(mktemp -d "$ROOT/.build/golden.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
mkdir "$WORK/cubiomes" "$WORK/out"
git -C "$WORK/cubiomes" init -q
git -C "$WORK/cubiomes" fetch -q --depth 1 "$REPO" "$COMMIT"
[ "$(git -C "$WORK/cubiomes" rev-parse FETCH_HEAD)" = "$COMMIT" ]
git -C "$WORK/cubiomes" -c advice.detachedHead=false checkout -q FETCH_HEAD
cp "$ROOT/scripts/seedmap/seedmap.c" "$ROOT/scripts/seedmap/golden.c" "$WORK/cubiomes/"
chmod -R a+rX "$WORK/cubiomes"; chmod a+rwx "$WORK/out"
# -ffp-contract=off: no fused multiply-add, the same arithmetic as the game and as the WebAssembly build.
BUILD='-O2 -fwrapv -ffp-contract=off -fno-fast-math noise.c biomes.c layers.c biomenoise.c generator.c finders.c util.c seedmap.c golden.c -lm'
if [ -n "${GOLDEN_CC:-}" ]; then
  # shellcheck disable=SC2086
  ( cd "$WORK/cubiomes" && "$GOLDEN_CC" $BUILD -o "$WORK/out/golden" && "$WORK/out/golden" > "$WORK/out/golden.json" )
else
  docker run --rm --network none -v "$WORK/cubiomes:/src:ro" -v "$WORK/out:/out" -w /src "$IMAGE" \
    sh -c "gcc $BUILD -o /tmp/golden && /tmp/golden > /out/golden.json"
fi
python3 -c 'import json,sys; json.load(open(sys.argv[1]))' "$WORK/out/golden.json"
cp "$WORK/out/golden.json" "$ROOT/tests/seedmap_golden.json"
echo "wrote tests/seedmap_golden.json ($(wc -c < "$ROOT/tests/seedmap_golden.json" | tr -d ' ') bytes)"
