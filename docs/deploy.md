# Deploying the schedule

How the jobs run on their UTC schedule. Times/cadence live in
`src/scheduler.py` (`JOBS`).

## A. One small VPS (recommended) — always-on, ~$4/mo

Cheapest reliable option; matches what's built (the `scheduler` loop).

```bash
# on a ~4GB VPS (e.g. Hetzner CAX11), with Docker installed:
git clone <repo> && cd findata
cp .env.example .env      # fill secrets (TIINGO_API_KEY, SEC_USER_AGENT, passwords)
docker compose up -d      # migrate (once) -> api + scheduler + dbs
```

- The `migrate` service applies Postgres + ClickHouse schemas before api/scheduler
  start (`service_completed_successfully`).
- `scheduler` runs `run_forever`: one tick/minute, fires jobs on their UTC minute,
  records each to `job_runs`, and on **startup runs any job whose last scheduled
  fire was missed** (reboot catch-up, 24h lookback).
- ClickHouse is memory-capped by `deploy/clickhouse/memory.xml` (server ceiling)
  and `users-memory.xml` (per-query ceiling and spill thresholds). Defaults are
  sized for a host with **>=16 GiB**: 14g container, 12 GiB server, 8 GiB query.

  Three numbers must stay ordered — `mem_limit` > `max_server_memory_usage` >
  `max_memory_usage` — so ClickHouse hits its OWN limit and fails one query,
  rather than being OOM-killed with the server going down. The spill thresholds
  sit below the per-query cap, or a query dies before it tries to spill.

  **On a 4 GiB box** set `CLICKHOUSE_MEM_LIMIT=6g` and lower the two XML files to
  4.5 GiB / 3 GiB with 512 MiB spill thresholds — the values these files held
  before. That profile runs the API fine; it is a full-universe `compute-metrics`
  rebuild that needs the headroom.
- Everything has `restart: unless-stopped`.

Back up the lake (the source of truth) nightly via host cron; ClickHouse is
disposable and rebuilt from silver:

```cron
0 8 * * *  R2_BUCKET=findata-lake DATA_DIR=/opt/findata/data /opt/findata/deploy/backup.sh backup
```

Restore + rebuild after a wipe:

```bash
R2_BUCKET=findata-lake DATA_DIR=./data deploy/backup.sh restore
findata rebuild-clickhouse        # drop -> re-apply DDL -> reload all silver
```

## B. One job at a time

`python -m src.run_job <job>` runs a single scheduled job and records it to
`job_runs`, for a one-off run or an external scheduler. The GitHub Actions cron
workflows that once ran the self-contained jobs this way (crypto, FX, EDGAR,
EOD, pushing silver to R2) were disabled and have been removed.

## CI validation

`.github/workflows/docker.yml` builds the images and smoke-tests the real stack on
every push/PR: `docker compose up -d --build api` (runs migrations, starts the API —
not the scheduler), waits for `/health`, then `scripts/smoke.sh` mints a key via the
admin API and confirms it authenticates cross-process, catalog/rank reach
ClickHouse, and the job-status endpoint reaches Postgres. Run the same smoke test
against any live API with `BASE=http://host:8000 ADMIN_TOKEN=... bash scripts/smoke.sh`.

## Which to use

Use **A**. **B** is for running one job outside the scheduler.
