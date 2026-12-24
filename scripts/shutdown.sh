#!/bin/bash
# GCE shutdown-script: runs on stop/restart. A normal stop allows ~90 s, but a
# Spot preemption only ~30 s, so wait less when preempted. itzg's server saves
# the world on SIGTERM; a 20 s save window fits inside Spot's 30 s.
TIMEOUT=60
if [ "$(curl -s -m 2 -H 'Metadata-Flavor: Google' \
  http://metadata.google.internal/computeMetadata/v1/instance/preempted 2>/dev/null)" = "TRUE" ]; then
  TIMEOUT=20
fi
if [ -f /mnt/world/compose.yml ] && command -v docker >/dev/null 2>&1; then
  echo "shutdown: stopping server (timeout ${TIMEOUT}s)" >> /var/log/mc-startup.log
  docker compose -f /mnt/world/compose.yml stop -t "$TIMEOUT" >> /var/log/mc-startup.log 2>&1
fi
sync
