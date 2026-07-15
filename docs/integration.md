# Integration

Two ways to exercise the platform end-to-end.

## A. Full stack (Docker) — production shape

```bash
cp .env.example .env          # fill secrets
docker compose up -d          # clickhouse, postgres, redis, api, scheduler
python -m src.load.migrate    # apply ClickHouse DDL
python -m src.cli ingest edgar --date $(date +%F)      # companyfacts -> silver
python -m src.cli load financials_std --date $(date +%F)  # silver -> ClickHouse
curl -H "X-API-Key: $KEY" localhost:8000/v1/metrics/AAPL?metric=roic
```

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

## API smoke (no ClickHouse)

`TestClient` with a fake client dependency exercises auth + routing:
`/health` (open), `/v1/*` → 401 without `X-API-Key`, 200 with a minted key.
Mint one: `python -m src.cli create-api-key --plan pro --email you@example.com`.
