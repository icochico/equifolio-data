# Integration

Two ways to exercise the platform end-to-end.

## A. Full stack (Docker) — production shape

```bash
cp .env.example .env          # fill secrets
docker compose up -d          # clickhouse, postgres, redis, api, scheduler
python -m src.load.migrate    # apply ClickHouse DDL
python -m src.cli ingest edgar --cik 320193 --date $(date +%F)   # companyfacts -> silver
python -m src.cli load financials_std --date $(date +%F)         # silver -> ClickHouse
curl -H "X-API-Key: $KEY" localhost:8000/v1/metrics/AAPL?metric=roic
```

The `scheduler` container runs the batch (all active CIKs) automatically: its
entrypoint builds a Postgres connection, calls `runtime.default_runners` (add a
ClickHouse client to also wire `load:all`/`bootstrap:cusip`), and hands them to
`scheduler.run_forever` with `runtime.pg_recorder` (writes each run to `job_runs`).
Jobs scheduled but not yet wired to a source are logged at startup and skipped.

## B. No-Docker validation (chdb) — what CI / a laptop can run

Embedded ClickHouse (`chdb`) runs the engine's generated SQL over the silver
Parquet in-process — no server needed. This is how the integration tests validate
the whole chain:

```
companyfacts (live SEC)
  -> normalize.standardize_company  -> silver Parquet (financials_std)
  -> wide.financials_q_sql          -> financials_q relation
  -> executors[...] / compiled SQL  -> run in chdb -> metric values
```

Run the integration tests (skip automatically if `chdb`/`polars` absent):

```bash
pip install -e '.[dev]'   # includes chdb
pytest tests/test_integration_chdb.py tests/test_api_app.py -q
```

Verified live on real data: AAPL FY quarters — net_margin ≈ 29% / 26%,
ROE ≈ 85% / 79%; the dei cover-page share dates correctly drop out as phantom
quarters (see `transform/wide.py`).

## Scheduler

`src/scheduler.py` is the cron core the `scheduler` container runs (times UTC):
ingests staggered overnight (edgar 03:00, form4 04:00, 13f 05:00), `load:all`
07:00, `ingest:eod` 22:30 on weekdays, and weekly symbol/CUSIP refresh Sunday.
Inspect what fires when without running the loop:

```bash
python -m src.scheduler --at 2026-07-14T22:30   # -> ['ingest:eod']
python -m src.scheduler --at 2026-07-19T07:30   # -> ['bootstrap:cusip']
```

The container wires `run_forever(runners, recorder)` where `recorder` writes each
outcome to `job_runs`; `tick` runs every due job and records ok/error per run.

## API smoke (no ClickHouse)

`TestClient` with a fake client dependency exercises auth + routing:
`/health` (open), `/v1/*` → 401 without `X-API-Key`, 200 with a minted key.
Mint one: `python -m src.cli create-api-key --plan pro --email you@example.com`.
