#!/usr/bin/env bash
# Build functions/static/seedmap/cubiomes.wasm, the seed viewer's prediction engine, from source.
#
#   scripts/build-seedmap-wasm.sh           # rebuild the file and its SHA256SUMS line
#   scripts/build-seedmap-wasm.sh --check   # rebuild somewhere else and fail unless it is
#                                           # byte for byte the committed file (CI runs this)
#
# What goes in, all of it pinned:
#   - cubiomes (https://github.com/Cubitect/cubiomes, MIT) at one commit, fetched by its hash.
#     git checks what it downloads against that hash, so the source can't change under us.
#   - scripts/seedmap/seedmap.c, this repo's own wrapper around it.
#   - Emscripten's official compiler image, by digest (one per CPU type; both give the same file).
# The compile runs with no network. Nothing prebuilt is downloaded: the .wasm in the repo is
# only ever the output of this script, and --check proves it.
#
# Needs: git, docker. To move to a newer cubiomes or compiler, change the pins below, run this,
# run the tests (tests/test_seedmap.py compares the engine with values from a native build of the
# same commit, see scripts/seedmap/golden.c) and commit the new .wasm with its checksum.
set -euo pipefail

CUBIOMES_REPO="https://github.com/Cubitect/cubiomes.git"
CUBIOMES_COMMIT="e61f90580cbdd883214a8054670dacae655e59c0"   # 2024-11-10, "Renamed MC_1_21_2 to MC_1_21_3"
EMSDK_VERSION="4.0.10"
EMSDK_AMD64="emscripten/emsdk@sha256:90b757eb11fa9a0e3ce4d2d9f76d932a56018e4accc37b5a28b2783751e60eb7"   # 4.0.10
EMSDK_ARM64="emscripten/emsdk@sha256:46566098d0e12a11aed071a4aaa20e6a626ab3d011a246846ae2423a21b659d9"   # 4.0.10-arm64

# The whole surface of the module: scripts/seedmap/seedmap.c. Keep in step with engine.js.
EXPORTS="_sm_abi,_sm_bytes,_sm_out,_sm_setup,_sm_biomes,_sm_structures,_sm_strongholds,_sm_spawn,_sm_end_gateways,_sm_slime,_sm_biome_name,_sm_biome_color"
CUBIOMES_SOURCES="noise.c biomes.c layers.c biomenoise.c generator.c finders.c util.c"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEST="$ROOT/functions/static/seedmap"
CHECK=0
[ "${1:-}" = "--check" ] && CHECK=1

case "$(uname -m)" in
  x86_64|amd64) IMAGE="$EMSDK_AMD64" ;;
  arm64|aarch64) IMAGE="$EMSDK_ARM64" ;;
  *) echo "unsupported CPU: $(uname -m)" >&2; exit 1 ;;
esac
# For checking that both images give the same file: SEEDMAP_IMAGE_ARCH=amd64 on an arm64 machine (slow, emulated).
case "${SEEDMAP_IMAGE_ARCH:-}" in
  amd64) IMAGE="$EMSDK_AMD64"; PLATFORM="--platform=linux/amd64" ;;
  arm64) IMAGE="$EMSDK_ARM64"; PLATFORM="--platform=linux/arm64" ;;
  "") PLATFORM="" ;;
  *) echo "SEEDMAP_IMAGE_ARCH must be amd64 or arm64" >&2; exit 1 ;;
esac

sha256() { if command -v sha256sum >/dev/null; then sha256sum "$1" | cut -d' ' -f1; else shasum -a 256 "$1" | cut -d' ' -f1; fi; }

# Under the repo (.build/ is gitignored), not the system temp folder: some Docker set-ups
# (Colima, Docker Desktop) only share the home folder with containers.
mkdir -p "$ROOT/.build"
WORK="$(mktemp -d "$ROOT/.build/seedmap.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/cubiomes" "$WORK/src" "$WORK/out"

echo "cubiomes $CUBIOMES_COMMIT"
git -C "$WORK/cubiomes" init -q
git -C "$WORK/cubiomes" fetch -q --depth 1 "$CUBIOMES_REPO" "$CUBIOMES_COMMIT"
[ "$(git -C "$WORK/cubiomes" rev-parse FETCH_HEAD)" = "$CUBIOMES_COMMIT" ] || { echo "fetched the wrong commit" >&2; exit 1; }
git -C "$WORK/cubiomes" -c advice.detachedHead=false checkout -q FETCH_HEAD
git -C "$WORK/cubiomes" fsck --no-dangling --strict >/dev/null

# One flat source folder, mounted at a fixed path so no host path can end up in the output.
for f in $CUBIOMES_SOURCES; do cp "$WORK/cubiomes/$f" "$WORK/src/"; done
cp "$WORK/cubiomes"/*.h "$WORK/src/"
cp -R "$WORK/cubiomes/tables" "$WORK/src/tables"
cp "$ROOT/scripts/seedmap/seedmap.c" "$WORK/src/"
chmod -R a+rX "$WORK/src"; chmod a+rwx "$WORK/out"

echo "emscripten $EMSDK_VERSION ($IMAGE)"
# -fwrapv: cubiomes' own makefile sets it (its arithmetic relies on wrapping, as Java's does).
# -ffp-contract=off: no fused multiply-add, so every float is computed the way the game computes it.
# shellcheck disable=SC2086
docker run --rm --network none $PLATFORM \
  -v "$WORK/src:/src:ro" -v "$WORK/out:/out" -w /src -e EM_CACHE=/tmp/emcache -e SOURCE_DATE_EPOCH=0 \
  "$IMAGE" \
  emcc -O2 -fwrapv -ffp-contract=off -fno-fast-math -Wall -Wextra -Wno-unused-parameter \
    $CUBIOMES_SOURCES seedmap.c \
    --no-entry -sSTANDALONE_WASM=1 -sALLOW_MEMORY_GROWTH=1 -sINITIAL_MEMORY=16777216 -sMAXIMUM_MEMORY=268435456 \
    -sSTACK_SIZE=1048576 -sEXPORTED_FUNCTIONS="$EXPORTS" \
    -o /out/cubiomes.wasm

BUILT="$WORK/out/cubiomes.wasm"
[ -s "$BUILT" ] || { echo "no output" >&2; exit 1; }
SUM="$(sha256 "$BUILT")"
echo "built cubiomes.wasm: $(wc -c < "$BUILT" | tr -d ' ') bytes, sha256 $SUM"

if [ "$CHECK" = 1 ]; then
  WANT="$(sha256 "$DEST/cubiomes.wasm")"
  LISTED="$(awk '$2 == "cubiomes.wasm" { print $1 }' "$DEST/SHA256SUMS")"
  [ "$SUM" = "$WANT" ] || { echo "MISMATCH: the committed cubiomes.wasm ($WANT) is not what the sources build" >&2; exit 1; }
  [ "$SUM" = "$LISTED" ] || { echo "MISMATCH: SHA256SUMS lists $LISTED" >&2; exit 1; }
  cmp -s "$WORK/cubiomes/LICENSE" "$DEST/LICENSE-cubiomes.txt" || { echo "MISMATCH: LICENSE-cubiomes.txt is not cubiomes' LICENSE" >&2; exit 1; }
  echo "ok: the committed file is this build"
  exit 0
fi

mkdir -p "$DEST"
cp "$BUILT" "$DEST/cubiomes.wasm"
cp "$WORK/cubiomes/LICENSE" "$DEST/LICENSE-cubiomes.txt"
printf '%s  cubiomes.wasm\n%s  LICENSE-cubiomes.txt\n' "$SUM" "$(sha256 "$DEST/LICENSE-cubiomes.txt")" > "$DEST/SHA256SUMS"
echo "wrote $DEST/cubiomes.wasm"
