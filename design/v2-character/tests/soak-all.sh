#!/bin/sh
# The full 3-minute matrix: every location, keyboard (desktop) and touch (phone), plus hands-off ambient runs.
# Usage: tests/soak-all.sh <output-dir>   (needs dev_server.py running with MOCK_FAST=1)
cd "$(dirname "$0")/.." || exit 1
OUT=${1:?output dir}; mkdir -p "$OUT"; : > "$OUT/soak-results.jsonl"
run() { node tests/soak.mjs "$@" >> "$OUT/soak-results.jsonl" 2>> "$OUT/soak-errors.log"; }
run keys-meadow  keys  "loc=meadow&me=pixel_pal"          185 "$OUT/keys-meadow.mp4" &
run keys-island  keys  "loc=island&weather=snow"          185 &
run keys-camp    keys  "loc=camp&weather=rain&me=Lefty_Lou" 185 "$OUT/keys-camp-rain.mp4" &
run keys-field   keys  "loc=field&me=RetroRita"           185 &
run touch-meadow touch "loc=meadow&weather=rain"          185 &
run touch-island touch "loc=island&me=BlockFan_42"        185 "$OUT/touch-island-phone.mp4" &
wait
run touch-camp   touch "loc=camp"                         185 &
run touch-field  touch "loc=field&weather=snow"           185 &
run amb-meadow   ambient "loc=meadow&tod=sunset"          185 &
run amb-island   ambient "loc=island&tod=night"           185 "$OUT/ambient-island-night.mp4" &
run amb-camp     ambient "loc=camp"                       185 &
run amb-field    ambient "loc=field"                      185 &
wait
echo done >> "$OUT/soak-errors.log"
