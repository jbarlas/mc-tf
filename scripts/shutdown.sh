#!/bin/bash
# GCE shutdown-script: runs on stop/restart (~90s budget on a normal stop,
# ~30s on Spot preemption). itzg's server saves the world on SIGTERM.
if [ -f /mnt/world/compose.yml ] && command -v docker >/dev/null 2>&1; then
  docker compose -f /mnt/world/compose.yml stop -t 60 >> /var/log/mc-startup.log 2>&1
fi
sync
