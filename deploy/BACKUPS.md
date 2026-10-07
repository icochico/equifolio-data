# Backups and restore — findata

| Store | Rebuildable? | Backup | Restore |
|---|---|---|---|
| Postgres (API keys, plans, symbol master, CUSIP map, job history) | **No** | `deploy/pg_backup.sh backup`, nightly | `pg_backup.sh restore <file>` |
| Data lake `data/` (filing archive + Parquet silver) | Only by re-crawling EDGAR for weeks | `deploy/backup.sh backup`, nightly | `backup.sh restore`, then `findata rebuild-clickhouse` |
| ClickHouse | Yes, from silver | none | `findata rebuild-clickhouse` |
| Redis | Yes (locks, rate counters, cache) | none | — |

Both scripts copy off the server with rclone, so the destination is any remote:
`BACKUP_REMOTE=s3:equifolio-backups/prod/postgres` and `…/prod/lake` on AWS. Give
the bucket versioning and a lifecycle rule (30 days for Postgres dumps).

```cron
0  8 * * *  cd /opt/findata && BACKUP_REMOTE=s3:equifolio-backups/prod/lake     deploy/backup.sh backup
15 8 * * *  cd /opt/findata && BACKUP_REMOTE=s3:equifolio-backups/prod/postgres deploy/pg_backup.sh backup
```

`pg_backup.sh` dumps in pg_dump's custom format and lists the archive before
copying it, so a truncated dump fails the job instead of being shipped.

## Drill, 6 October 2026

* Postgres: dumped the live database (2.1 MB), copied it to a stand-in remote,
  restored it into a fresh Postgres 16.15 container — 60 API keys and 4,076
  job runs, identical to the source.
* Lake: a silver dataset backed up and restored through `backup.sh` was
  byte-identical (`diff -r`).

Repeat both on each environment once it runs on a server.
