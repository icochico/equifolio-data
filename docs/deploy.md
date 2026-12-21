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
- `scheduler` runs five lanes (`src/scheduler.py`): pollers tick every minute; the daily and weekly jobs queue, one at a time, daily first,
  records each to `job_runs`, and on **startup runs any job whose last scheduled
  fire was missed** (catch-up, 7-day lookback) and retries a failed daily job twice.
- ClickHouse is memory-capped by `deploy/clickhouse/memory.xml` (server ceiling)
  and `users-memory.xml` (per-query ceiling and spill thresholds). Each value is
  read from an environment variable, with the file's own value as the default
  when it is unset:

  | variable | compose default (11.7 GiB VM) | XML default (>=16 GiB host) |
  |---|---|---|
  | `CLICKHOUSE_MEM_LIMIT` (container) | `7g` | — (Kamal: `memory: 14g`) |
  | `CLICKHOUSE_MAX_SERVER_MEMORY` | 6 GiB | 12 GiB |
  | `CLICKHOUSE_MAX_QUERY_MEMORY` | 4 GiB | 8 GiB |
  | `CLICKHOUSE_SPILL_BYTES` (group-by and sort) | 2 GiB | 4 GiB |
  | `CLICKHOUSE_MARK_CACHE_SIZE` | 512 MiB | 1 GiB |
  | `SCHEDULER_MEM_LIMIT` (scheduler container) | `4g` | — |

  `docker-compose.yml` passes the left column unless `.env` overrides it; a
  Kamal deploy passes nothing, so the XML defaults apply (`config/deploy.dev.yml`
  sets its own for the 6g dev box). On a >=16 GiB host running compose, set
  `CLICKHOUSE_MEM_LIMIT=14g` and the XML values in `.env`.

  Four numbers must stay ordered — `mem_limit` > server > query > spill — so
  ClickHouse hits its OWN limit and fails one query, rather than being
  OOM-killed with the server going down, and a query spills before it dies.
  A server ceiling above what the box can actually give is no ceiling: on the
  11.7 GiB Docker VM the 12 GiB default left ClickHouse sizing itself from the
  memory still free, which fell to ~4.5 GiB as the scheduler grew to 5.7 GiB
  (831 failed metric inserts on 9 November 2026). The compute inserts carry
  their own spill thresholds (`compute._MEMORY_SETTINGS`).

  The scheduler runs its heaviest Python jobs (`runtime.ISOLATED_JOBS`: ratings,
  market snapshot, business peers, named competitors) in a child process each,
  so their memory goes back to the OS when they finish;
  `SCHEDULER_ISOLATED_JOBS` (comma-separated, empty for none) replaces the
  list. Its `mem_limit` covers those children: one over it is killed and its
  job recorded as failed.

  **On a 4 GiB box** set `CLICKHOUSE_MEM_LIMIT=6g`, `CLICKHOUSE_MAX_SERVER_MEMORY=4831838208`
  (4.5 GiB), `CLICKHOUSE_MAX_QUERY_MEMORY=3221225472` (3 GiB) and
  `CLICKHOUSE_SPILL_BYTES=536870912` (512 MiB). That profile runs the API fine;
  it is a full-universe `compute-metrics` rebuild that needs the headroom.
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
