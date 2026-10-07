#!/usr/bin/env bash
# Rebuild the scheduler image from the working tree and restart the container.
#
# The scheduler bakes its code into the image, so a container started before a
# code change keeps running the old one indefinitely. That is not theoretical:
# one ran from 5 August to 8 September with none of the jobs added in between
# registered, load/compute disabled by a lost startup race, and nine days of
# silver partitions never loaded. Nothing surfaced it, because a scheduler
# running the wrong code looks exactly like a scheduler running.
#
# Safe to run on a schedule: docker layer caching makes an unchanged rebuild
# cheap, and `up -d` is a no-op when the image did not move.
set -euo pipefail

cd "$(dirname "$0")/.."
LOG_DIR="${FINDATA_LOG_DIR:-$HOME/Library/Logs/findata}"
mkdir -p "$LOG_DIR"
exec >> "$LOG_DIR/rebuild-scheduler.log" 2>&1

echo "===== $(date '+%Y-%m-%d %H:%M:%S') ====="

# Docker Desktop may not be up on a laptop that just woke. Exit 0 rather than
# failing: the next run will catch it, and a red launchd status every morning
# trains you to ignore it.
if ! docker info >/dev/null 2>&1; then
  echo "docker is not available; skipping this run"
  exit 0
fi

before=$(docker image inspect equifolio-data-scheduler --format '{{.Id}}' 2>/dev/null || echo none)
docker compose build scheduler
after=$(docker image inspect equifolio-data-scheduler --format '{{.Id}}' 2>/dev/null || echo none)

if [ "$before" = "$after" ]; then
  echo "image unchanged ($after); ensuring the container is up"
else
  echo "image rebuilt: $before -> $after"
fi

docker compose up -d scheduler

# Prove it: the job list is printed at boot, and a short list means jobs are
# missing. Recording it here gives a dated trail of what was actually wired.
sleep 10
docker compose logs scheduler --tail 40 2>&1 | grep -E "wired jobs|not yet wired|ClickHouse unavailable" || true
echo "done"
