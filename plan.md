# plan.md — Financial Data Platform (Scraper + Data API SaaS)

## Goal

Build a system that (1) collects financial data from free/public sources and (2) serves it to paying clients through a fast, well-documented REST API.

**v1 data scope:** EOD equity prices (OHLCV), company fundamentals (SEC EDGAR), crypto/FX OHLCV.
**Deployment target:** single VPS (Hetzner/DigitalOcean) with Docker Compose.

## Architecture

```
┌─────────────┐   ┌──────────────┐   ┌─────────────────┐   ┌────────────┐
│  Scrapers    │──▶│ Bronze (raw)  │──▶│ Silver (Parquet) │──▶│ ClickHouse │
│  (Python,    │   │ JSON/CSV on   │   │ cleaned, typed,  │   │ (serving)  │
│  scheduled)  │   │ disk, immut.  │   │ partitioned      │   │ MergeTree  │
└─────────────┘   └──────────────┘   └─────────────────┘   └─────┬──────┘
                                                                  │
                              ┌──────────┐    ┌─────────┐   ┌─────▼──────┐
                              │ Postgres  │◀──▶│ FastAPI  │◀──│   Redis    │
                              │ users/keys│    │ REST API │   │ rate limit │
                              └──────────┘    └─────────┘   │  + cache   │
                                                             └────────────┘
```

**Key decisions (do not change without discussion):**

- **Parquet on disk is the source of truth.** Raw payloads are never deleted or mutated. Everything downstream (ClickHouse included) is rebuildable from bronze/silver. Directory layout: `data/bronze/{source}/{dataset}/dt=YYYY-MM-DD/…` and `data/silver/{dataset}/dt=YYYY-MM-DD/*.parquet`.
- **ClickHouse is a disposable serving layer**, loaded from silver Parquet. Never the only copy of anything. Use native MergeTree tables for API queries; use `file()` table function over Parquet only for ad-hoc/backfill checks.
- **Postgres holds relational/operational data:** users, API keys, plans, usage counters, symbol master/metadata. Not time series.
- **Redis** for rate limiting and hot-response caching.
- **Scheduling:** cron inside a scheduler container running Python entrypoints (no Airflow/Dagster in v1 — keep ops light). Each job is an idempotent CLI command, e.g. `python -m ingest.run stooq_eod --date 2026-07-14`.
- **Idempotency everywhere:** re-running any job for any date must be safe (ClickHouse `ReplacingMergeTree` + deterministic Parquet paths that overwrite atomically).

## Data sources (v1)

| Dataset | Source | Method | Notes |
|---|---|---|---|
| EOD OHLCV (US equities/ETFs) | Stooq | CSV download | Free; verify redistribution terms; symbol universe from a static list first |
| Fundamentals | SEC EDGAR `companyfacts` + submissions APIs | JSON REST | Public domain, respect 10 req/s, set User-Agent header |
| Crypto OHLCV | Exchange APIs via CCXT (Binance, Coinbase, Kraken) | REST | Start with daily + hourly candles, top ~50 pairs |
| FX daily rates | ECB reference rates + exchangerate.host-style free sources | CSV/JSON | Daily fix rates |
| Symbol master + ticker↔CIK map | SEC company tickers JSON + exchange listings | JSON | Feeds `symbols` table. **Track historical ticker↔CIK** (tickers get reused/reassigned) — this is a persistent pain, budget for it |
| Corporate actions (dividends, splits) | Stooq adjustment factors / Nasdaq / SEC | CSV | Needed for correct `adj_close` and per-share continuity over time |
| Institutional holdings (13F) | SEC EDGAR 13F-HR filings | XML | Free, quarterly; ownership view + "smart money" derived metrics |
| Insider transactions (Form 4) | SEC EDGAR Form 4 | XML | Free; has transaction price → net insider buying, CEO/director activity |
| Activist positions (13D/13G) | SEC EDGAR 13D/13G | XML/HTML | Free; ownership % + activist stake changes |
| Short interest | FINRA short-interest files | CSV | Free, bi-monthly settlement dates |
| Sector/industry (SIC) | SEC EDGAR submissions (SIC code) | JSON | Classification + peer-grouping seed |
| Analyst / forward estimates (fwd P/E, revenue-growth, price targets, EPS estimates) | ❌ **no free redistributable source** | — | Deferred — see the Gold-layer "Known gap" note. Yahoo/FMP are ToS-restricted for the paid product |

⚠️ **Licensing rule:** before adding any new source, record its ToS/redistribution status in `docs/sources.md`. Do not scrape sources whose ToS prohibit redistribution (e.g. Yahoo Finance) for the paid product.

## Gold / derived layer (what consumers actually query)

EDGAR `companyfacts` is **raw XBRL**: thousands of us-gaap tags, the same economic
concept expressed under different tags across companies and years, plus custom
extension tags and dimensional (segment) facts. Storing the raw facts (the
`fundamentals` table) is correct as the point-in-time source of truth — but
**almost no consumer can use it directly.** The stock-comparison-api (our first
customer) reads *standardized statements* and *derived metrics*, not raw tags. So
add a **gold tier** (silver → gold, materialised into ClickHouse):

- **Tag-mapping curation** — a versioned map from us-gaap tags → a stable set of
  standardized fields (revenue, cost_of_revenue, gross_profit, operating_income,
  net_income, eps_basic, eps_diluted, shares_diluted, total_debt, cash, capex,
  operating_cf, free_cash_flow, …). **This is the real work of a fundamentals
  product** — budget for it explicitly. Keep it in-repo (`transform/gaap_map.yaml`),
  reviewed and versioned; fixes re-run from silver, never hand-edited into gold.
- **Standardized statements** — assembled income / balance / cash-flow rows per
  `(symbol, period_end, period_type)` from the mapped tags. PIT via `filed`.
- **Shares outstanding** as a first-class series (basic + diluted) — required for
  market cap, EV, and any per-share metric.
- **Derived metrics** — computed by joining price × shares × standardized
  fundamentals at each date: market_cap, enterprise_value, pe, pb, ps, ev_ebitda,
  ev_sales, gross/operating/net margin, roe/roa/roic, current/quick ratio,
  debt/equity, dividend_yield. These are exactly what the dashboard reads today
  from `financial_ratios` / `stock_fundamentals`.
- **Corporate actions** (dividends, splits), **institutional holdings (13F)**, and
  **short interest (FINRA)** — free, high-value datasets the dashboard already
  surfaces.

**Known gap — forward / analyst data.** Forward P/E, revenue-growth estimates,
price targets, and EPS estimates have **no free, redistributable source.** The
dashboard sources these from Yahoo, which *this platform's own licensing rule
forbids redistributing.* So v1 **cannot serve forward data**; the dashboard keeps
sourcing it externally until a licensed estimates feed is purchased. Leave a
`forward_estimates` dataset shape reserved so it can drop in later.

**First customer / consumption map.** The stock-comparison-api will migrate these
off Yahoo/FMP onto this platform: EOD prices, standardized statements, derived
ratios/metrics, shares outstanding, dividends/splits, 13F, short interest. It will
**keep sourcing externally**: forward estimates, analyst price targets, peers
(LLM-derived), and social sentiment. Track that split in `docs/consumers.md`.

## Metric catalog: registry + feasibility tiers

The long-term product is a large metric library (target ~300–500). Do NOT hand-code
that as v1; drive it from a **metric registry** — one spec per metric, versioned
in-repo (`metrics/registry/*.yaml`), each entry documenting: definition, exact
formula, required XBRL fields (with fallback tags), data tier (below), update
frequency, PIT notes, edge cases, difficulty, and whether it needs market price.
Implement a **core ~40–60 objectively-computable metrics first**; the registry
lets the rest land incrementally without re-architecting.

Classify every metric by data feasibility — this gates whether it can even exist:

- **Tier 1 — EDGAR/XBRL only** (the core, PIT-correct): revenue & margins, EBIT,
  EBITDA (= OperatingIncome + `DepreciationDepletionAndAmortization`), net income,
  EPS; OCF, CapEx, FCF (= OCF − CapEx), FCF margin, burn/runway; liquidity &
  leverage ratios, net debt, debt/EBITDA, interest coverage, book value; ROE/ROA/
  ROIC/ROCE/ROTC; all CAGRs; turnover/DSO/DIO/DPO/CCC; buybacks/dilution/payout;
  stability scores; Piotroski F-Score, Beneish M-Score, Sloan/accrual ratios;
  **Rule of 40** (rev-growth% + FCF-margin% — the one computable SaaS metric).
  Every Tier-1 metric depends on the us-gaap tag map (the hard part).
- **Tier 2 — EDGAR + market price** (feasible: we ingest EOD prices): market cap,
  enterprise value, EV/Revenue, EV/EBITDA, P/E, P/S, P/B, P/FCF, FCF yield,
  dividend yield, **Altman Z-Score** (its equity-value term needs price).
- **Tier 3 — NOT available from public filings (do not promise from free data):**
  - **Forward P/E, PEG** → need analyst forward EPS/growth; no free redistributable
    source (same wall as the dashboard's forward-metrics).
  - **SaaS unit economics** — Magic Number, LTV/CAC, Net/Gross Revenue Retention,
    CAC payback, Burn Multiple, Sales Efficiency, Customer Growth — require
    ARR/customers/CAC/churn, which are **not in standardized XBRL**. Infeasible at
    universe scale; at best best-effort per-company from prose.
  - **Recurring Revenue, Organic Revenue Growth, Normalized/Owner Earnings** —
    non-standardized / judgment; document assumptions, don't present as objective.
  - **Composite scores** (Moat, Compounder, Quality, Risk, Financial-Health, …) —
    fine to ship, but they are **our opinionated formulas, not data**: version them
    in the registry and label them clearly so they aren't mistaken for filings-derived facts.

## Formula engine (roadmap — v2, not v1)

Expose a small expression language (`ROIC * GrossMargin`, `(RevenueGrowth *
GrossMargin) / DebtToEquity`) compiled to ClickHouse SQL over the `metrics` table —
a real differentiator. Non-negotiable guardrails:
- **Parse to an AST; never string-interpolate user input into SQL.** Whitelist
  metric identifiers and functions (`AVG/MAX/MIN/MEDIAN/PERCENTILE/RANK/CAGR/YOY/
  QOQ/MOVING_AVG/Z_SCORE`); compile to parameterized expressions only.
- **Enforce point-in-time inside the compiled query** (as-of `filed`) or every
  screen has look-ahead bias.
- Cross-sectional functions (RANK/PERCENTILE/Z_SCORE over the universe) are cheap
  in ClickHouse but scan-heavy — materialize/cache popular screens.
Ship fixed metrics in v1; add the engine once the registry and `metrics` table are stable.

## Repo structure

```
findata/
├── docker-compose.yml
├── .env.example
├── Makefile                  # make up, make ingest DATE=…, make backfill, make test
├── pyproject.toml            # uv or pip-tools; single package, Python 3.12
├── src/
│   ├── ingest/               # one module per source
│   │   ├── base.py           # BaseScraper: fetch → write bronze → parse → write silver
│   │   ├── stooq.py
│   │   ├── edgar.py
│   │   ├── ccxt_crypto.py
│   │   └── fx.py
│   ├── transform/            # bronze → silver cleaning (pandas/polars)
│   ├── load/                 # silver → ClickHouse loaders (clickhouse-connect)
│   ├── api/                  # FastAPI app
│   │   ├── main.py
│   │   ├── routes/           # prices.py, fundamentals.py, crypto.py, fx.py, symbols.py
│   │   ├── auth.py           # API-key middleware (keys hashed in Postgres)
│   │   ├── ratelimit.py      # Redis sliding window, per-plan limits
│   │   └── models.py         # Pydantic response schemas
│   ├── db/
│   │   ├── clickhouse/ddl/   # *.sql, numbered migrations
│   │   └── postgres/         # SQLAlchemy models + Alembic
│   └── cli.py                # typer CLI: ingest, load, backfill, create-api-key
├── tests/
├── data/                     # gitignored; bronze/ silver/
└── docs/
    ├── sources.md
    └── api.md                # or rely on FastAPI /docs
```

## ClickHouse schema (core tables)

```sql
-- EOD equity bars
CREATE TABLE eod_bars (
    symbol       LowCardinality(String),
    dt           Date,
    open Float64, high Float64, low Float64, close Float64,
    volume       UInt64,
    adj_close    Float64,
    source       LowCardinality(String),
    ingested_at  DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, dt)
PARTITION BY toYYYYMM(dt);

-- Crypto candles (daily + hourly in one table)
CREATE TABLE crypto_ohlcv (
    exchange LowCardinality(String),
    pair     LowCardinality(String),
    interval LowCardinality(String),   -- '1d' | '1h'
    ts       DateTime,
    open Float64, high Float64, low Float64, close Float64,
    volume Float64,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (exchange, pair, interval, ts)
PARTITION BY toYYYYMM(ts);

-- Fundamentals: point-in-time facts from EDGAR companyfacts
CREATE TABLE fundamentals (
    cik        UInt64,
    symbol     LowCardinality(String),
    concept    LowCardinality(String),  -- us-gaap tag, e.g. 'Revenues'
    unit       LowCardinality(String),
    period_end Date,
    fy         UInt16, fp LowCardinality(String),  -- FY/Q1..Q4
    value      Float64,
    filed      Date,                    -- filing date → point-in-time queries
    form       LowCardinality(String),  -- 10-K, 10-Q
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, concept, period_end, filed);

-- FX daily
CREATE TABLE fx_rates (
    base LowCardinality(String), quote LowCardinality(String),
    dt Date, rate Float64,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (base, quote, dt);
```

### Gold tables (derived from silver — the layer consumers actually query)

```sql
-- Standardized statements (mapped from us-gaap tags via transform/gaap_map.yaml).
-- One row per company-period per statement; PIT via `filed`.
CREATE TABLE financials_std (
    symbol       LowCardinality(String),
    cik          UInt64,
    statement    LowCardinality(String),   -- 'income' | 'balance' | 'cashflow'
    period_end   Date,
    period_type  LowCardinality(String),   -- 'quarterly' | 'annual' | 'ttm'
    fy UInt16, fp LowCardinality(String),
    field        LowCardinality(String),   -- 'revenue','net_income','eps_diluted',…
    value        Float64,
    filed        Date,
    map_version  LowCardinality(String),   -- which gaap_map produced this
    ingested_at  DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, statement, period_end, field, filed)
PARTITION BY toYYYYMM(period_end);

-- Shares outstanding (basic + diluted) — first-class series for cap/EV/per-share.
CREATE TABLE shares_outstanding (
    symbol LowCardinality(String), period_end Date,
    basic Float64, diluted Float64, filed Date,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, period_end, filed);

-- Derived valuation/quality metrics: price × shares × standardized fundamentals.
CREATE TABLE metrics (
    symbol LowCardinality(String), dt Date,
    market_cap Float64, enterprise_value Float64,
    pe Float64, pb Float64, ps Float64, ev_ebitda Float64, ev_sales Float64,
    gross_margin Float64, operating_margin Float64, net_margin Float64,
    roe Float64, roa Float64, roic Float64,
    current_ratio Float64, quick_ratio Float64, debt_to_equity Float64,
    dividend_yield Float64,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, dt)
PARTITION BY toYYYYMM(dt);

-- Corporate actions
CREATE TABLE corporate_actions (
    symbol LowCardinality(String), dt Date,
    kind LowCardinality(String),      -- 'dividend' | 'split'
    amount Float64,                   -- dividend/share, or split ratio (e.g. 4.0 = 4:1)
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, dt, kind);

-- Institutional holdings (EDGAR 13F-HR), quarter-end snapshots
CREATE TABLE institutional_holdings (
    holder_cik UInt64, holder_name LowCardinality(String),
    symbol LowCardinality(String), cusip FixedString(9),
    period_end Date, shares Float64, value Float64,
    filed Date, ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, period_end, holder_cik);

-- Short interest (FINRA settlement dates)
CREATE TABLE short_interest (
    symbol LowCardinality(String), settlement_date Date,
    short_interest UInt64, avg_daily_volume UInt64, days_to_cover Float64,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, settlement_date);

-- Insider transactions (EDGAR Form 4) — has transaction price
CREATE TABLE insider_transactions (
    symbol LowCardinality(String), insider_name String,
    insider_role LowCardinality(String),   -- CEO/CFO/Director/10%owner/…
    txn_date Date, code LowCardinality(String),   -- 'P' buy | 'S' sell | 'A' award …
    shares Float64, price Float64, value Float64,
    filed Date, ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, txn_date, insider_name);

-- Activist / >5% positions (EDGAR 13D/13G)
CREATE TABLE activist_positions (
    symbol LowCardinality(String), filer_name String,
    filing_type LowCardinality(String),    -- '13D' | '13G'
    pct_of_class Float64, shares Float64,
    event_date Date, filed Date,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, filed, filer_name);

-- Registry-keyed long metric store: the extended catalog + what the formula
-- engine compiles against. The fixed-wide `metrics` table stays for the hot core
-- set; this holds the long tail without a schema change per metric.
CREATE TABLE metric_values (
    symbol LowCardinality(String),
    metric LowCardinality(String),          -- registry id, e.g. 'roic','rule_of_40'
    dt Date,                                -- as-of (join key; PIT via source filed)
    period_type LowCardinality(String),     -- 'quarterly'|'annual'|'ttm'|'daily'
    value Float64,
    map_version LowCardinality(String),
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (metric, symbol, dt)
PARTITION BY toYYYYMM(dt);
```

## API design (v1)

All endpoints require `X-API-Key`. JSON responses; `format=csv` optional.

```
GET /v1/symbols?exchange=&search=
GET /v1/eod/{symbol}?from=&to=&adj=true
GET /v1/fundamentals/{symbol}?concept=Revenues&period=annual   # raw us-gaap facts
GET /v1/statements/{symbol}?statement=income&period=quarterly  # standardized (gold)
GET /v1/metrics/{symbol}?from=&to=              # derived pe/ev/margins/… time series
GET /v1/metrics/{symbol}/snapshot               # latest key metrics
GET /v1/holders/{symbol}?period=latest          # 13F institutional holdings
GET /v1/short-interest/{symbol}?from=&to=
GET /v1/actions/{symbol}                         # dividends + splits
GET /v1/crypto/{exchange}/{pair}?interval=1d&from=&to=
GET /v1/fx/{base}/{quote}?from=&to=
GET /v1/usage                                   # caller's quota status
GET /health                                     # no auth
```

Plans (enforced by Redis rate limiter, plan stored on the key in Postgres):
free = 100 req/day, 1 yr history; pro = 10k req/day, full history. Billing (Stripe) is **out of scope for v1** — keys created manually via CLI.

## Milestones

Work sequentially. Each milestone ends with its verification step passing.

### M0 — Scaffold
- Repo layout above, `pyproject.toml`, ruff + pytest, `docker-compose.yml` with clickhouse, postgres, redis, api, scheduler services; `.env.example`; Makefile.
- ✅ Verify: `docker compose up -d` healthy; `make test` runs a trivial test.

### M1 — Ingestion pipeline (one source end-to-end: Stooq EOD)
- `BaseScraper` contract: `fetch()` writes bronze exactly as received; `parse()` → validated polars DataFrame; `write_silver()` → Parquet (atomic tmp+rename). Pydantic/pandera validation; structured logging; retry with backoff.
- Symbol universe: static `symbols.csv` (S&P 500 to start) loaded into Postgres.
- CLI: `python -m src.cli ingest stooq_eod --date YYYY-MM-DD` and `--backfill FROM TO`.
- ✅ Verify: run for 5 symbols × 30 days; bronze + silver files exist; re-run produces identical silver (idempotent); pytest unit tests on parser with fixture files.

### M2 — ClickHouse load
- DDL migration runner (plain numbered .sql files, applied via CLI).
- Loader: silver Parquet → `INSERT INTO … FROM file/stream` with clickhouse-connect; `OPTIMIZE … FINAL` optional dedupe.
- CLI: `python -m src.cli load eod --date …`.
- ✅ Verify: row counts match silver; `SELECT` for a known symbol/date returns correct values vs. source CSV; double-load doesn't duplicate rows.

### M3 — API core
- FastAPI + `/v1/eod`, `/v1/symbols`, `/health`. Async ClickHouse queries, Pydantic schemas, pagination, from/to validation, 404s for unknown symbols.
- ✅ Verify: pytest + httpx integration tests against docker ClickHouse; p95 < 100 ms for 1-symbol 1-yr query (measure with a simple script).

### M4 — Auth, rate limiting, usage
- API keys: `ak_…` shown once, sha256 stored in Postgres; plan column. Middleware auth. Redis sliding-window limiter per key. `/v1/usage`. CLI `create-api-key --plan pro --email …`.
- ✅ Verify: tests for missing/invalid/revoked keys; limiter returns 429 with `Retry-After`; usage counts accurate.

### M5 — Remaining sources
- EDGAR fundamentals (companyfacts; map CIK↔ticker; respect rate limits), CCXT crypto (daily+hourly, top 50 pairs), ECB FX. Corresponding loaders + endpoints.
- ✅ Verify: spot-check AAPL revenue vs. actual 10-K figure; BTC/USDT candle vs. exchange UI; EURUSD vs. ECB published rate.

### M5.5 — Gold / normalization layer (the fundamentals product)
This is where a fundamentals platform earns its keep — the biggest single effort, not a footnote to M5.
- `transform/gaap_map.yaml`: versioned us-gaap-tag → standardized-field map; a transform that assembles `financials_std` + `shares_outstanding` from the raw `fundamentals` facts (handle tag variants, extension tags, restatements via `filed`).
- `metrics` builder: join EOD price × shares × standardized fundamentals per date → market_cap, EV, pe/pb/ps/ev_ebitda/ev_sales, margins, roe/roa/roic, ratios, dividend_yield.
- Ingest corporate actions, 13F (EDGAR), short interest (FINRA); loaders + endpoints (`/v1/statements/{symbol}`, `/v1/metrics/{symbol}`, `/v1/holders/{symbol}`, `/v1/short-interest/{symbol}`).
- ✅ Verify: `financials_std` revenue/net_income/EPS for AAPL & 3 mixed-tag names (e.g. a bank, a REIT) match the 10-K within rounding; `metrics.pe` for a known date matches price ÷ TTM EPS by hand; a coverage report shows % of the S&P 500 with a non-null standardized revenue for the last 8 quarters (this % is the real product-quality KPI).

### M6 — Scheduler + ops
- Scheduler container: cron entries per job (EOD after US close 22:30 UTC weekdays; crypto hourly; EDGAR daily; FX daily). Job wrapper records run status to Postgres `job_runs` table.
- Backups: nightly `pg_dump` + tar of silver Parquet to offsite (rclone to R2/B2). ClickHouse is rebuildable — not backed up.
- Ops docs: `docs/runbook.md` (deploy, restore, add a source).
- ✅ Verify: kill ClickHouse volume, rebuild entirely from silver via `make rebuild`; scheduled job runs and records status.

## Out of scope for v1

Stripe billing, websockets/streaming, intraday equity data (licensing), a web dashboard, Kafka/queues, Kubernetes. Design so none of these are precluded.

## Conventions for Claude Code

- Python 3.12, polars preferred over pandas, type hints everywhere, ruff + pytest must pass before completing a milestone.
- All timestamps UTC. All money/price fields Float64 (document precision caveat); no silent unit conversions. **Fundamentals values** (revenue in billions) lose low-digit precision as Float64 — store the as-reported value/unit from EDGAR faithfully in bronze/silver and treat gold Float64 as derived; revisit Decimal if a client needs exact reconciliation.
- Every scraper must: write bronze before parsing, be idempotent, set a descriptive User-Agent, respect per-source rate limits in `docs/sources.md`.
- Never commit `data/`, `.env`, or real API keys. Secrets via env vars only.
- When a source's format breaks, fix the parser and re-run from bronze — never hand-edit silver.
