#!/usr/bin/env bash
# Nightly Postgres backup. Postgres is the one findata store that cannot be
# rebuilt — API keys, plans, the symbol master and the CUSIP map — so it is
# dumped in full every night and copied off the server.
#
#   BACKUP_REMOTE   any rclone remote and path, e.g. s3:equifolio-backups/prod/postgres
#   BACKUP_DIR      local staging directory (default ./backups/postgres)
#   KEEP_DAYS       local dumps to keep (default 7); the remote keeps what its
#                   bucket lifecycle rule says
#
# Host cron, after the 07:00 load:
#   15 8 * * *  cd /opt/findata && BACKUP_REMOTE=s3:equifolio-backups/prod/postgres deploy/pg_backup.sh backup
#
# Usage: pg_backup.sh backup | restore <dump-file> | verify <dump-file>
set -euo pipefail

: "${BACKUP_DIR:=./backups/postgres}"
: "${KEEP_DAYS:=7}"
DB="${POSTGRES_DB:-findata}"
USER_="${POSTGRES_USER:-findata}"

case "${1:-}" in
  backup)
    mkdir -p "$BACKUP_DIR"
    out="$BACKUP_DIR/findata-$(date -u +%Y%m%dT%H%M%SZ).dump"
    # Custom format: compressed, and pg_restore can list and verify it.
    docker compose exec -T postgres pg_dump -U "$USER_" -d "$DB" -Fc > "$out"
    docker compose exec -T postgres pg_restore --list < "$out" > /dev/null
    echo "[pg_backup] $out ($(du -h "$out" | cut -f1)), verified"
    if [ -n "${BACKUP_REMOTE:-}" ]; then
      rclone copy "$out" "$BACKUP_REMOTE" --stats-one-line
      echo "[pg_backup] copied to $BACKUP_REMOTE"
    else
      echo "[pg_backup] BACKUP_REMOTE not set: kept locally only" >&2
    fi
    find "$BACKUP_DIR" -name 'findata-*.dump' -mtime +"$KEEP_DAYS" -delete
    ;;
  verify)
    docker compose exec -T postgres pg_restore --list < "${2:?dump file}" | grep -c "TABLE DATA" | xargs echo "[pg_backup] tables with data:"
    ;;
  restore)
    # Into the running Postgres, replacing what is there. Stop api and
    # scheduler first.
    docker compose exec -T postgres pg_restore -U "$USER_" -d "$DB" --clean --if-exists --no-owner < "${2:?dump file}"
    echo "[pg_backup] restored ${2}"
    ;;
  *)
    echo "usage: $0 backup | verify <file> | restore <file>" >&2
    exit 2
    ;;
esac
