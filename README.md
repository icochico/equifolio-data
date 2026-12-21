# equifolio-data

The data platform behind **Equifolio.ai**. The code, CLI and services call it `findata`.

| Repository | What it is |
|---|---|
| [equifolio-dashboard](https://github.com/icochico/equifolio-dashboard) | The web app, on port 3000 |
| [equifolio-api](https://github.com/icochico/equifolio-api) | The API the app calls, which reads this platform first, on port 3001 |
| **equifolio-data** (this one) | This platform: its HTTP API (port `API_HOST_PORT`, 8010 in local development) and the scheduler |

It is a financial data platform built mostly from public SEC filings. It fetches EDGAR data on a
schedule, keeps every document as received, standardises it, and serves statements, ratios,
ownership, insider trading, fund holdings, events and prices through a keyed HTTP API.

One rule shapes the design: **every row must be either resellable or labelled as not.**
Data derived from SEC filings is public domain and can be sold. Vendor data (Yahoo bars, Cboe
quotes, FINRA short interest) is kept for internal use, and a licence gate stops it reaching
customer API keys. See [Licensing](#licensing).

## Architecture

```
SEC EDGAR · FINRA · ECB · vendors
        │  fetch on a schedule — no reader ever triggers a fetch
        ▼
bronze    data/bronze/   payloads exactly as served, never rewritten
        │  parse · standardise · dedupe
        ▼
silver    data/silver/   Parquet per dataset and ingest date — the source of truth
        │  load (rebuildable at will)
        ▼
ClickHouse               serving tables (ReplacingMergeTree) + computed metric_values
Postgres                 API keys, plans, symbol master, CUSIP map — the tier to back up
Redis                    rate limits, response cache, cross-process job locks
        │
        ▼
FastAPI  /v1/*           X-API-Key auth · licence gate applied in SQL, per plan
```

ClickHouse can be deleted and rebuilt from silver (`make rebuild`). Postgres cannot, so it is
the one store that needs a backup.

## Quick start

Requires Docker. Full walkthrough: [docs/local-testing.md](docs/local-testing.md).

```bash
cp .env.example .env            # set SEC_USER_AGENT="Your Name you@example.com"
docker compose up -d --build    # clickhouse, postgres, redis, migrate, api, scheduler
```

The `migrate` service applies the Postgres and ClickHouse schemas before `api` and
`scheduler` start. The API listens on `${API_HOST_PORT:-8000}`; interactive docs are at
`/docs`.

Seed a few companies and mint a key from a local virtualenv:

```bash
python -m venv .venv && source .venv/bin/activate
pip install --require-hashes -r requirements-dev.lock && pip install --no-deps -e .
export CLICKHOUSE_HOST=localhost CLICKHOUSE_DB=findata
export DATABASE_URL=postgresql://findata:change_me@localhost:5432/findata

findata seed-demo                                        # EDGAR fundamentals for a handful of tickers
findata create-api-key --plan pro --email you@example.com # prints the key once

curl -H "X-API-Key: $KEY" "localhost:8000/v1/metrics/AAPL?metric=roe"
```

ClickHouse, Postgres and Redis are published on `127.0.0.1` only, and Redis requires `REDIS_PASSWORD`.
With `APP_ENV=production` the API and scheduler refuse to start while any password is a repository placeholder
(`change_me`, `ci-admin-token`) or too short. Production
deployment (Caddy, TLS, backups) is covered in [docs/deploy.md](docs/deploy.md).

## What it holds

| Dataset | Source | Resellable |
|---|---|---|
| `financials_std` — income, balance sheet, cash flow | SEC XBRL (10-K, 10-Q, 20-F); IPO prospectus (424B4) for listings of the last 400 days, until their filings cover the periods (`tag` `prospectus:<accession>`) | yes |
| `metric_values` — ~110 ratios, growth, scores, valuation multiples | computed from the above + filing-derived prices | yes |
| `institutional_holdings`, `institutional_option_positions` | SEC 13F | yes |
| `insider_transactions` | SEC Forms 3/4/5 | yes |
| `etf_holdings`, `fund_filings`, `fund_nav`, `fund_vehicles` | SEC N-PORT, N-CSR, fund XBRL | yes |
| `activist_positions` | SEC Schedule 13D/13G | yes |
| `eightk_events`, `earnings_releases`, `company_guidance`, `eps_guidance`, `corporate_deals` | SEC 8-K and its exhibits | yes |
| `earnings_projections` | derived from each company's filing rhythm | yes |
| `company_profiles`, `company_narrative`, `adr_ratios`, `corporate_actions` | SEC submissions, 10-K Item 1, filings | yes |
| `price_marks` | 13F / N-PORT value ÷ shares, and SEC fails-to-deliver prices | yes |
| `fails_to_deliver` | SEC fails-to-deliver files, 2004 onward | yes |
| `fx_rates` | ECB reference rates and central banks | yes |
| `short_interest` | FINRA | display only (see below) |
| `eod_bars`, `price_analytics` | Yahoo daily bars, and indicators computed from them | no — internal only |
| `options_sentiment` | Cboe delayed quotes | no — internal only |
| `crypto_ohlcv` | Coinbase public market data | no — internal only |

`GET /v1/admin/inventory` reports every table's size, coverage, freshness and licence from
the live stores.

## API

All `/v1` routes take an `X-API-Key` header. Plans are `free`, `pro` and `internal`; the
`internal` plan (our own dashboard) sees everything, the others see only resellable data.
Reference: [docs/api.md](docs/api.md).

| Area | Routes |
|---|---|
| Statements and metrics | `/statements/{symbol}` · `/metrics/{symbol}` · `/ratios/{symbol}` · `/fundamentals` · `/catalog` · `/explain/{symbol}` |
| Screening | `/rank` · `/screen` · `/compare` |
| Company | `/profile/{symbol}` · `/peers/{symbol}` · `/symbols` · `/research/{symbol}` |
| Earnings | `/earnings/{symbol}` · `/earnings-dates/{symbol}` · `/earnings-calendar` · `/guidance/{symbol}` |
| Events | `/events/{symbol}` · `/deals/{symbol}` |
| Ownership | `/holders/{symbol}` · `/option-positions/{symbol}` · `/insider-transactions/{symbol}` · `/insider-activity/{symbol}` |
| Funds | `/etf-holdings/{symbol}` · `/etf-exposure/{symbol}` |
| Prices | `/price-marks/{symbol}` · `/public-closes/{symbol}` · `/fails-to-deliver/{symbol}` · `/eod/{symbol}` |
| Market colour | `/short-interest/{symbol}` · `/sentiment/{symbol}` · `/fear-greed/{symbol}` |
| Admin (`ADMIN_TOKEN`) | `/admin/inventory` · `/admin/quality` · `/admin/jobs` · `/admin/keys` · `/admin/stats` |

A Python client lives in [`sdk/`](sdk/README.md).

## Licensing

`src/api/licensing.py` is the single source of truth for what may be resold:

- `NON_REDISTRIBUTABLE` names each withheld dataset, the terms that forbid resale, and the
  attribution the source requires.
- Price sources are registered in `src/ingest/eod.py`. A vendor feed becomes servable to
  customers only when it is registered with `redistributable=True` and a named licence.
  Filing-derived prices (`sec_13f`, `sec_nport`, `sec_ftd`) are listed in `DERIVED_SOURCES`.
- `/v1/eod` filters unlicensed rows in SQL. A refused dataset returns 403 with the reason.
- **FINRA short interest** is refused on customer API plans. FINRA's terms allow it to be
  *displayed* inside a paid product at no incremental fee, credited to FINRA, and never
  exported. The `bundle` field records this.

Free to obtain is not the same as free to resell. Classify every new source in those two
registries before it is served.

## Scheduler

`python -m src.scheduler` (the `scheduler` container) runs every job on a UTC timetable in
`src/scheduler.py`. Highlights:

| When (UTC) | Jobs |
|---|---|
| Every few minutes, market hours | `ingest:realtime` (EDGAR current feed), `ingest:earnings-flash` |
| Daily 02:00–08:00 | `ingest:8k`, `ingest:edgar`, `ingest:form4`, `ingest:13f`, `ingest:short-interest`, `ingest:revenue-breakdown`, `load:all` (07:00), `compute:metrics` (07:30), `compute:price-analytics` |
| Weekdays evening | `ingest:fx`, `ingest:options-sentiment`, `ingest:eod` |
| Sundays | `ingest:symbols`, `ingest:ftd`, `ingest:13f-bulk`, `ingest:nport`, `ingest:form4-bulk`, `derive:price-marks`, `ingest:narrative`, `derive:business-peers`, `derive:segment-markets` (14:50), `ops:archive-bronze` |

`derive:segment-markets` (`src/transform/segment_markets.py`, table `segment_markets`) maps each
company's newest annual product (or segment) split onto the shared market list
(`metrics/config/markets.yaml`) for `/v1/compare-overlap`: one Claude Haiku call per company with
its business description, kept only when every line maps to a listed market and the mapped
revenue covers the total within 2% (`market_map.mapping_checks`); otherwise nothing is written.
Hand-set mappings in `metrics/config/market_overrides.yaml` (`<cik>: {"<label as filed>": <market>}`)
win over the model's. The weekly run maps only companies with a label that has no row yet and
stops after 20 failures in a row. The endpoint also maps a company on demand: it reads `pending`
while that runs, `mapped` once written, `no_segment_data` with no split, and `unmapped` for
24 hours after a failed mapping before it tries again.

Jobs hold a renewed Redis lease so two processes never run the same job, and a missed run is
caught up when the scheduler wakes. Run any job once with `python -m src.run_job <name>`.
After changing code, rebuild the images, apply any new DDL, then recreate the services:
`docker compose build migrate api scheduler && docker compose run --rm migrate && docker compose up -d --no-build --force-recreate api scheduler`.
Building only `api scheduler` leaves the `migrate` image stale, and a new DDL file is never applied.

The GitHub Actions `cron-*` workflows duplicate this schedule and are disabled on purpose.

## Working on it

```bash
make test      # pytest
make lint      # ruff check
make fmt       # ruff format
make logs      # follow the containers
make rebuild   # rebuild ClickHouse from silver
# Dependencies are locked with hashes. After changing pyproject.toml:
uv pip compile pyproject.toml --universal --generate-hashes -o requirements.lock
uv pip compile pyproject.toml --extra dev --universal --generate-hashes -o requirements-dev.lock
findata --help # ingest, load, compute-metrics, backfill-ownership, create-api-key …
```

Most ingesters also run directly, e.g. `python -m src.ingest.ftd backfill 2017-09`.

The SEC asks for a descriptive `SEC_USER_AGENT` with a contact address and at most ten
requests a second; every EDGAR call goes through a shared throttle in `src/ingest/sec.py`.

## Layout

```
src/ingest/      one module per source: fetch → bronze, parse → silver
src/transform/   derived datasets (price marks, peers)
src/load/        silver → ClickHouse, metric computation
src/api/         FastAPI app, queries, licensing, auth, rate limits
src/db/          Postgres and ClickHouse schemas and migrations
src/scheduler.py the job timetable
metrics/         metric registry, engine and screen definitions
sdk/             Python client
deploy/          ClickHouse config, Caddyfile
docs/            API, sources, deployment and gap analyses
tests/           pytest suite
```

## Further reading

- [docs/sources.md](docs/sources.md) — every source, its cadence and terms
- [docs/price-feed.md](docs/price-feed.md) — why prices are the hard part, and how a licensed feed plugs in
- [docs/integration.md](docs/integration.md) and [docs/consumers.md](docs/consumers.md) — how the dashboard consumes the API
- [docs/deploy.md](docs/deploy.md) — running it on a server
