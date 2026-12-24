#!/bin/bash
# mc-autooff: powers the VM off once the Minecraft container has stopped.
# Installed to /usr/local/sbin/mc-autooff and run as a systemd service by the
# startup script on every boot.
#
# Two rules, checked every POLL seconds:
#  1. Fast path, after "armed": the container has exited cleanly (exit 0, or
#     its log shows itzg's "[Autostop]" stop) and stayed stopped for IDLE_GRACE.
#     That is the normal "nobody online for 15 minutes" auto-off.
#  2. Safety net: the container has not been running for DOWN_LIMIT, whatever
#     the reason (startup script failed, crash loop, Docker missing...).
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
#
# Hold it (maintenance): sudo touch /mnt/world/data/.skip-stop
# That same file also pauses itzg's autostop. Remove it when done.
set -u

POLL=${POLL:-15}
IDLE_GRACE=${IDLE_GRACE:-120}
DOWN_LIMIT=${DOWN_LIMIT:-1800}
ARMED=/run/mc-autooff.armed
HOLD=/mnt/world/data/.skip-stop

log() { echo "mc-autooff: $*"; }

down_since=$(date +%s)
log "watching (grace ${IDLE_GRACE}s, safety net ${DOWN_LIMIT}s)"

while sleep "$POLL"; do
  now=$(date +%s)

  if [ -e "$HOLD" ]; then
    down_since=$now
    continue
  fi

  state=$(docker inspect -f '{{.State.Status}} {{.State.ExitCode}}' mc 2>/dev/null || echo "missing -1")
  status=${state% *}
  code=${state#* }

  if [ "$status" = "running" ]; then
    down_since=$now
    continue
  fi

  down_for=$((now - down_since))

  if [ -e "$ARMED" ] && [ "$status" = "exited" ] && [ "$down_for" -ge "$IDLE_GRACE" ]; then
    if [ "$code" = "0" ] || docker logs --tail 200 mc 2>&1 | grep -q '\[Autostop\]'; then
      log "server stopped (exit $code) ${down_for}s ago: powering off"
      systemctl poweroff
      exit 0
    fi
  fi

  if [ "$down_for" -ge "$DOWN_LIMIT" ]; then
    log "server not running for ${down_for}s (status $status, exit $code): powering off"
    systemctl poweroff
    exit 0
  fi
done
