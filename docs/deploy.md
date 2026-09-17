# Deploying the schedule

Two supported ways to run jobs on their UTC schedule. Times/cadence live in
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

## B. GitHub Actions cron ($0 compute) — for the self-contained jobs

Each job is a scheduled workflow that runs on an ephemeral runner and pushes the
new silver partition to R2 (additive). Entry point: `python -m src.run_job <job>`.

- `cron-crypto.yml`, `cron-fx.yml` — **no database needed**, work as-is.
- `cron-edgar.yml`, `cron-eod.yml` — need `DATABASE_URL` (a managed Postgres, e.g.
  Neon) for the symbol universe; they batch the whole universe, so the VPS is the
  better host at scale.

Repo secrets: `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_ENDPOINT`,
`R2_BUCKET`, `SEC_USER_AGENT`, and `DATABASE_URL` + `TIINGO_API_KEY` for the
db-backed jobs. Repo variables (optional): `EOD_PROVIDER`, `CRYPTO_PROVIDER`.

Caveats: GH cron timing is best-effort (minutes of drift — fine for daily bars),
and **scheduled workflows auto-disable after 60 days of repo inactivity**.

## CI validation

`.github/workflows/docker.yml` builds the images and smoke-tests the real stack on
every push/PR: `docker compose up -d --build api` (runs migrations, starts the API —
not the scheduler), waits for `/health`, then `scripts/smoke.sh` mints a key via the
admin API and confirms it authenticates cross-process, catalog/rank reach
ClickHouse, and the job-status endpoint reaches Postgres. Run the same smoke test
against any live API with `BASE=http://host:8000 ADMIN_TOKEN=... bash scripts/smoke.sh`.

## Which to use

Start with **A** — it's reliable, cheap, and zero re-architecture. Move
individual self-contained jobs to **B** only to drive idle compute to zero; the
`run_job` entrypoint makes that a drop-in.
