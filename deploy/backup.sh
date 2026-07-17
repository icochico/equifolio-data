#!/usr/bin/env bash
# Back up / restore the Parquet data lake (the source of truth) to Cloudflare R2
# via rclone. ClickHouse is NOT backed up — rebuild it with `findata
# rebuild-clickhouse` after a restore.
#
# One-time setup on the VPS:
#   apt-get install -y rclone
#   rclone config    # create a remote named "r2" (S3-compatible: R2 endpoint + keys)
#   export R2_BUCKET=findata-lake DATA_DIR=/opt/findata/data
#
# Daily backup via host cron (08:00 UTC, after the 07:00 load):
#   0 8 * * *  R2_BUCKET=findata-lake DATA_DIR=/opt/findata/data /opt/findata/deploy/backup.sh backup
#
# Usage: backup.sh backup | restore
set -euo pipefail

: "${R2_BUCKET:?set R2_BUCKET (the rclone R2 bucket name)}"
: "${DATA_DIR:=./data}"
REMOTE="${R2_REMOTE:-r2}:${R2_BUCKET}/data"

case "${1:-}" in
  backup)
    echo "[backup] $DATA_DIR -> $REMOTE"
    rclone sync "$DATA_DIR" "$REMOTE" --transfers 8 --checksum --stats-one-line
    echo "[backup] done"
    ;;
  push)
    # Additive upload (never deletes remote) — for CI runs that produce only a
    # new dated partition and must not clobber history.
    echo "[push] $DATA_DIR -> $REMOTE (copy)"
    rclone copy "$DATA_DIR" "$REMOTE" --transfers 8 --stats-one-line
    echo "[push] done"
    ;;
  restore)
    echo "[restore] $REMOTE -> $DATA_DIR"
    mkdir -p "$DATA_DIR"
    rclone sync "$REMOTE" "$DATA_DIR" --transfers 8 --checksum --stats-one-line
    echo "[restore] done — now: findata rebuild-clickhouse"
    ;;
  *)
    echo "usage: $0 backup|push|restore" >&2
    exit 2
    ;;
esac
