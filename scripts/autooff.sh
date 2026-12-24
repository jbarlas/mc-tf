#!/bin/bash
# mc-autooff: powers the VM off once the Minecraft container has stopped.
# Installed to /usr/local/sbin/mc-autooff and run as a systemd service by the
# startup script on every boot.
#
# Three rules, checked every POLL seconds:
#  1. Fast path, after "armed": the container has exited cleanly (exit 0, or
#     its log shows itzg's "[Autostop]" stop) and stayed stopped for IDLE_GRACE.
#     That is the normal "nobody online for 15 minutes" auto-off.
#  2. Safety net: the container has not been running for DOWN_LIMIT, whatever
#     the reason (startup script failed, crash loop, Docker missing...).
#  3. Hung server, after "armed": the container is running but the server has
#     not answered a status ping (mc-monitor, the same check autostop uses) for
#     HEALTH_LIMIT. Covers a stuck Forge install or a frozen server, where
#     autostop never starts counting. Nobody can be playing on a server that
#     doesn't answer pings, and 60 min is far longer than a Forge install.
#     If the image has no mc-monitor, this rule is skipped (logged once).
#
# Every docker call has a timeout, so a frozen Docker daemon can't stall the
# loop: it then looks like "container not running" and rule 2 applies.
#
# Why it cannot loop or fire early:
#  - "armed" is a file in /run (tmpfs, empty on every boot) that the startup
#    script creates only after `docker compose up -d` has (re)started the
#    container. The stale exited container left over from the previous session
#    therefore never triggers the fast path on the next boot.
#  - A Forge install runs inside a *running* container, so neither rule sees
#    it as down; itzg's autostop timer only starts once the server listens.
#  - DOWN_LIMIT (30 min) is far longer than the first boot's Docker install
#    and image pull.
#  - After a poweroff nothing restarts the VM; only the start page does.
#  - The unit is also enabled at boot as a backstop (in case the startup script
#    never runs); with no "armed" marker only the 30-min safety net applies.
#
# mc-agent holds it too while it switches worlds (it stops the container on
# purpose): /run/mc-agent.busy, honoured only while younger than BUSY_LIMIT so
# a crashed agent can't keep the VM up forever.
#
# Web map: on the fast path only (a clean stop after play), the VM first runs
# `mc-agent map`, which renders the map for worlds that changed and uploads it
# (see mc-agent.py). `timeout` kills it after MAP_LIMIT seconds, so the VM
# powers off that much later at the latest, plus up to about 80 s of clean-up
# (20 s for `timeout` to kill a stuck step, then two docker calls of at most
# 30 s each), whatever the render does. MAP_LIMIT=0 (the map is off) skips
# the step. A stop from the page or the budget switch
# goes through the shutdown script instead and never waits for a render; the
# change marker stays, so the map catches up after the next session.
#
# Hold it (maintenance): sudo touch /mnt/world/data/.skip-stop
# That same file also pauses itzg's autostop. Remove it when done.
set -u

POLL=${POLL:-15}
IDLE_GRACE=${IDLE_GRACE:-120}
DOWN_LIMIT=${DOWN_LIMIT:-1800}
HEALTH_LIMIT=${HEALTH_LIMIT:-3600}
HEALTH_EVERY=${HEALTH_EVERY:-60}
# The paths and the agent command can be replaced, for the tests only (the unit
# file sets none of them).
ARMED=${ARMED:-/run/mc-autooff.armed}
HOLD=${HOLD:-/mnt/world/data/.skip-stop}
BUSY=${BUSY:-/run/mc-agent.busy}
MAP_BUSY=${MAP_BUSY:-/run/mc-map.busy}
MC_AGENT=${MC_AGENT:-/usr/local/sbin/mc-agent}
BUSY_LIMIT=${BUSY_LIMIT:-900}
MAP_LIMIT=${MAP_LIMIT:-0}
case "$MAP_LIMIT" in ''|*[!0-9]*) MAP_LIMIT=0 ;; esac
[ "$MAP_LIMIT" -le 3600 ] || MAP_LIMIT=3600

log() { echo "mc-autooff: $*"; }
d() { timeout 30 docker "$@"; }
health_check=unknown # unknown | yes | no (does the image have mc-monitor?)

down_since=$(date +%s)
healthy_at=$down_since
checked_at=0
log "watching (grace ${IDLE_GRACE}s, safety net ${DOWN_LIMIT}s, hung server ${HEALTH_LIMIT}s)"

poweroff_now() {
  log "$1: powering off"
  systemctl poweroff
  exit 0
}

# Time-boxed map update. Returns 0 if the VM should now power off, 1 if the
# server came back meanwhile (mc-agent switched worlds during the render).
map_step() {
  [ "$MAP_LIMIT" -gt 0 ] || return 0
  log "updating the map (at most ${MAP_LIMIT}s)"
  timeout -k 20 "$MAP_LIMIT" /usr/bin/python3 -I "$MC_AGENT" map \
    || log "map update ended early (status $?)"
  d rm -f mc-map >/dev/null 2>&1
  rm -f "$MAP_BUSY"
  [ "$(d inspect -f '{{.State.Status}}' mc 2>/dev/null)" != "running" ]
}

while sleep "$POLL"; do
  now=$(date +%s)

  busy=no
  if [ -e "$BUSY" ]; then
    busy_at=$(stat -c %Y "$BUSY" 2>/dev/null || echo 0)
    [ $((now - busy_at)) -lt "$BUSY_LIMIT" ] && busy=yes
  fi

  if [ -e "$HOLD" ] || [ "$busy" = yes ]; then
    down_since=$now
    healthy_at=$now
    continue
  fi

  state=$(d inspect -f '{{.State.Status}} {{.State.ExitCode}}' mc 2>/dev/null || echo "missing -1")
  status=${state% *}
  code=${state#* }

  if [ "$status" = "running" ]; then
    down_since=$now
    if [ ! -e "$ARMED" ]; then
      healthy_at=$now
    elif [ $((now - checked_at)) -ge "$HEALTH_EVERY" ]; then
      checked_at=$now
      if [ "$health_check" = unknown ]; then
        if d exec mc sh -c 'command -v mc-monitor' >/dev/null 2>&1; then
          health_check=yes
        else
          health_check=no
          log "mc-monitor not found in the container: hung-server rule disabled"
        fi
      fi
      if [ "$health_check" = no ]; then
        healthy_at=$now
      elif d exec mc mc-monitor status --host localhost --port 25565 --timeout 10s >/dev/null 2>&1; then
        healthy_at=$now
      elif [ $((now - healthy_at)) -ge "$HEALTH_LIMIT" ]; then
        poweroff_now "server running but not answering status pings for $((now - healthy_at))s"
      fi
    fi
    continue
  fi
  healthy_at=$now
  health_check=unknown

  down_for=$((now - down_since))

  if [ -e "$ARMED" ] && [ "$status" = "exited" ] && [ "$down_for" -ge "$IDLE_GRACE" ]; then
    if [ "$code" = "0" ] || d logs --tail 200 mc 2>&1 | grep -q '\[Autostop\]'; then
      if map_step; then
        poweroff_now "server stopped (exit $code) ${down_for}s ago"
      fi
      log "server is running again: not powering off"
      down_since=$(date +%s)
      continue
    fi
  fi

  if [ "$down_for" -ge "$DOWN_LIMIT" ]; then
    poweroff_now "server not running for ${down_for}s (status $status, exit $code)"
  fi
done
