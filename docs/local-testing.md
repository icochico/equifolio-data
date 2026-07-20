# Testing on localhost

Bring the stack up, seed a little data, mint a key, hit the API.

## 1. Start the stack

```bash
cp .env.example .env         # set SEC_USER_AGENT="you name you@email"; leave DB creds as-is
docker compose up -d --build # clickhouse, postgres, redis, api (:8000), scheduler; migrations auto-apply
```

The `migrate` service applies the Postgres + ClickHouse schemas before `api`/`scheduler` start.

## 2. Seed a little data

The scheduler only runs jobs on their UTC cron times, so a fresh DB has empty
metrics. Populate a handful of companies end-to-end from a local venv pointed at
the containers' published ports:

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e .
export SEC_USER_AGENT="you name you@email"      # SEC requires a descriptive UA
export CLICKHOUSE_HOST=localhost CLICKHOUSE_DB=findata
export DATABASE_URL=postgresql://findata:change_me@localhost:5432/findata

findata seed-demo        # EDGAR fundamentals for ~6 tickers -> ClickHouse -> metric_values
```

## 3. Mint an API key

Keys live in Postgres, so a key minted here works against the running API container:

```bash
findata create-api-key --plan pro --email you@example.com   # prints the key once
export KEY=<the key it printed>
```

## 4. Call the API

```bash
curl localhost:8000/health

curl -H "X-API-Key: $KEY" "localhost:8000/v1/catalog" | jq '.count'
curl -H "X-API-Key: $KEY" "localhost:8000/v1/rank?metric=roe&limit=10" | jq
curl -H "X-API-Key: $KEY" "localhost:8000/v1/screen?filter=roe:gte:15&filter=net_margin:gte:20&order_by=roe" | jq
curl -H "X-API-Key: $KEY" "localhost:8000/v1/metrics/AAPL?metric=roe" | jq
```

Interactive API docs: <http://localhost:8000/docs>.

## Notes

- No Docker? Run ClickHouse + Postgres however you like and point `CLICKHOUSE_HOST`
  / `DATABASE_URL` at them; steps 2–4 are identical. `uvicorn src.api.main:app` runs
  the API directly.
- `seed-demo` loads EDGAR fundamentals only, so valuation/price/ownership metrics
  stay empty until those feeds are ingested (they need a price feed / 13F / Form 4).
  `roe`, `net_margin`, `roic`, `gross_margin`, the scores, etc. will be populated.
- Re-run `findata seed-demo` (or `findata compute-metrics`) after ingesting more.
