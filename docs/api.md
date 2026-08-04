# findata API reference

Fundamentals, derived metrics, scores, and ownership data built from SEC/EDGAR
filings — as a REST API.

- **Base URL:** `https://api.findata.example` (locally: `http://localhost:8000`)
- **Interactive docs:** [`/docs`](/docs) (Swagger UI) · machine schema at [`/openapi.json`](/openapi.json)
- **Content type:** all responses are JSON.

---

## Authentication

Every `/v1` request must carry your API key in the `X-API-Key` header. Keys look
like `ak_...` and are issued by an operator (see [Admin API](#admin-api)).

```bash
curl https://api.findata.example/v1/usage \
  -H "X-API-Key: ak_your_key_here"
```

Missing or invalid key → **401**:

```json
{ "detail": "missing X-API-Key" }
```

`GET /health` is the only unauthenticated endpoint.

---

## Plans & rate limits

| Plan  | Requests / day | History window |
|-------|----------------|----------------|
| free  | 100            | last 1 year    |
| pro   | 10,000         | full history   |

- Limits are counted **per key, per UTC day**. Every response includes:
  - `X-RateLimit-Limit` — your plan's daily allowance
  - `X-RateLimit-Remaining` — requests left today
- Exceeding the limit returns **429** with `Retry-After: 86400`.
- **History window:** on the `free` plan, time-series endpoints (`/metrics`,
  `/statements`, `/eod`) are clamped to the last year; `pro` returns full history.

Check your current usage any time:

```bash
curl https://api.findata.example/v1/usage -H "X-API-Key: $KEY"
```
```json
{ "plan": "pro", "daily_requests": 10000, "used_today": 4,
  "remaining": 9996, "history_years": null }
```

---

## Errors

Errors use the standard envelope `{"detail": "..."}` with an HTTP status:

| Status | Meaning |
|--------|---------|
| 400 | Bad request — unknown metric, malformed filter, missing params |
| 401 | Missing/invalid API key |
| 429 | Daily rate limit reached (`Retry-After` header set) |
| 503 | A feature is disabled (e.g. billing without a webhook secret) |

Values that are unavailable are returned as `null` (never `NaN`).

---

## Data endpoints

All under `/v1`, all require `X-API-Key`.

### `GET /catalog` — list available metrics

Discover every metric and score, with metadata. Optional `?category=` filter
(e.g. `profitability`, `valuation`, `market`, `scores`).

```bash
curl "https://api.findata.example/v1/catalog?category=profitability" -H "X-API-Key: $KEY"
```
```json
{ "count": 6, "metrics": [
  { "id": "effective_tax_rate", "name": "Effective Tax Rate",
    "category": "profitability", "unit": "ratio", "tier": 1 }
] }
```

### `GET /rank` — rank the universe by a metric

| Param    | Type | Default | Notes |
|----------|------|---------|-------|
| `metric` | str  | —       | required; must be a catalog id |
| `desc`   | bool | `true`  | highest-first |
| `limit`  | int  | `50`    | ≤ 500 |
| `offset` | int  | `0`     | pagination |

```bash
curl "https://api.findata.example/v1/rank?metric=net_margin&limit=3" -H "X-API-Key: $KEY"
```
```json
{ "metric": "net_margin", "order": "desc", "limit": 3, "offset": 0,
  "results": [
    { "rank": 1, "symbol": "GOOGL", "value": 93.6534 },
    { "rank": 2, "symbol": "NVDA",  "value": 71.4587 },
    { "rank": 3, "symbol": "MSFT",  "value": 38.3394 }
  ] }
```

### `GET /screen` — filter the universe

Apply one or more `filter=metric:op:value` conditions (repeat `filter` to AND
them). Operators: `gte`, `lte`, `gt`, `lt`, `eq`.

| Param      | Type       | Default | Notes |
|------------|------------|---------|-------|
| `filter`   | str (repeat) | —     | required; `metric:op:value` |
| `order_by` | str        | first filter's metric | catalog id |
| `desc`     | bool       | `true`  | |
| `limit`    | int        | `50`    | ≤ 500 |
| `offset`   | int        | `0`     | pagination |

```bash
curl -G "https://api.findata.example/v1/screen" -H "X-API-Key: $KEY" \
  --data-urlencode "filter=roe:gte:15" \
  --data-urlencode "filter=net_margin:gte:20" \
  --data-urlencode "order_by=roe"
```
```json
{ "filters": ["roe:gte:15", "net_margin:gte:20"], "limit": 50, "offset": 0,
  "count": 2, "results": [ { "symbol": "MSFT", "roe": 35.94, "net_margin": 38.34 } ] }
```

Each result row carries `symbol` plus one field per filtered/ordered metric.

### `GET /compare` — symbol × metric matrix

| Param     | Type | Notes |
|-----------|------|-------|
| `symbols` | str  | comma-separated, ≤ 50 |
| `metrics` | str  | comma-separated catalog ids, ≤ 50 |

```bash
curl "https://api.findata.example/v1/compare?symbols=AAPL,MSFT&metrics=net_margin,roe" \
  -H "X-API-Key: $KEY"
```
```json
{ "symbols": ["AAPL","MSFT"], "metrics": ["net_margin","roe"],
  "data": [
    { "symbol": "AAPL", "net_margin": 26.6027, "roe": 162.5468 },
    { "symbol": "MSFT", "net_margin": 38.3394, "roe": 35.9378 }
  ] }
```

Missing cells are `null`.

### `GET /explain/{symbol}` — trace a value to its filing

Every number is auditable: this returns the metric's value, the formula that
produced it, and each standardized fact that fed it — with the **source us-gaap
tag**, the period it covers, and the date it was filed with the SEC.

```bash
curl "https://api.findata.example/v1/explain/AAPL?metric=net_margin" -H "X-API-Key: $KEY"
```
```json
{ "symbol": "AAPL", "metric": "net_margin", "value": 27.2252,
  "as_of": "2026-06-27", "unit": "percent", "tier": 1,
  "definition": "Net income as a share of revenue.",
  "formula": "(net_income / revenue) * 100",
  "inputs": ["net_income", "revenue"],
  "sources": [
    { "fact": "net_income", "value": 29789000000.0, "period_end": "2026-06-27",
      "filed": "2026-07-31", "source_tag": "NetIncomeLoss" },
    { "fact": "revenue", "value": 109417000000.0, "period_end": "2026-06-27",
      "filed": "2026-07-31",
      "source_tag": "RevenueFromContractWithCustomerExcludingAssessedTax" }
  ],
  "as_reported_filed": "2026-07-31" }
```

Reconcile it yourself: `29,789 / 109,417 × 100 = 27.23`. `as_reported_filed` is
the newest filing any input came from — i.e. when the value became knowable.

### `GET /metrics/{symbol}` — one metric's time series

Query `?metric=<id>`. Points are `(dt, value)`, oldest→newest, clamped to the
plan's history window.

```bash
curl "https://api.findata.example/v1/metrics/AAPL?metric=net_margin" -H "X-API-Key: $KEY"
```
```json
{ "symbol": "AAPL", "metric": "net_margin",
  "points": [ { "dt": "2025-12-27", "value": 29.28 },
              { "dt": "2026-03-28", "value": 26.60 } ] }
```

### `GET /statements/{symbol}` — standardized financials

| Param       | Default     | Notes |
|-------------|-------------|-------|
| `statement` | `income`    | `income` \| `balance` \| `cash_flow` |
| `period`    | `quarterly` | `quarterly` \| `annual` |

```json
{ "symbol": "AAPL", "statement": "income", "period": "quarterly",
  "rows": [ { "period_end": "2026-03-28", "field": "revenue", "value": 95359000000.0 } ] }
```

### `GET /holders/{symbol}` — top institutional holders

Latest reported quarter's largest 13F holders. `?limit=` (default 25, ≤ 100).

```json
{ "symbol": "AAPL",
  "holders": [ { "name": "VANGUARD GROUP INC", "cik": 102909,
                 "shares": 1300000000.0, "value": 260000000000.0 } ] }
```

### `GET /eod/{symbol}` — end-of-day price bars

Requires `from` and `to` (YYYY-MM-DD); clamped to the plan's history window.

```bash
curl "https://api.findata.example/v1/eod/AAPL?from=2026-01-01&to=2026-03-31" -H "X-API-Key: $KEY"
```
```json
{ "symbol": "AAPL", "bars": [ { "dt": "2026-01-02", "open": 210.0, "high": 212.5,
  "low": 209.1, "close": 211.8, "volume": 45000000.0, "adj_close": 211.3 } ] }
```

### `GET /usage` — your plan & remaining quota

See [Plans & rate limits](#plans--rate-limits).

---

## Metric units

The `unit` field on each catalog entry tells you how to read a value:

- `percent` — already ×100 (e.g. `net_margin: 26.6` means 26.6%)
- `ratio` — a fraction (e.g. `current_ratio: 1.28`, `effective_tax_rate: 0.21`)
- `currency` / `shares` — absolute magnitudes
- `score` — a 0–100 composite (the `scores` category)

---

## Python SDK

```bash
pip install ./sdk    # findata-sdk
```
```python
from findata import FindataClient, FindataError

with FindataClient("https://api.findata.example", api_key="ak_...") as fd:
    fd.rank("roe", limit=10)
    fd.screen(["roe:gte:15", "net_margin:gte:20"], order_by="roe")
    fd.compare(["AAPL", "MSFT"], ["net_margin", "roe"])
    fd.metric("AAPL", "net_margin")
    fd.usage()

    try:
        fd.rank("not_a_metric")
    except FindataError as e:
        print(e.status, e.detail)   # 400 unknown metric 'not_a_metric'
```

`FindataError` carries `.status` and `.detail`; a `429` is raised when the daily
limit is hit. See [`sdk/README.md`](../sdk/README.md).

---

## Admin API

Operator-only, gated by an `X-Admin-Token` header (set `ADMIN_TOKEN`; when unset
these return 503). Not for end users.

| Method & path | Purpose |
|---------------|---------|
| `POST /v1/admin/keys` | Mint a key — `{email, plan}` → the key (shown once) |
| `GET /v1/admin/keys` | List keys (`?email=` filter); never returns plaintext |
| `POST /v1/admin/keys/revoke` | `{key_hash}` → deactivate |
| `GET /v1/admin/jobs` | Per-job health + hours since last success (freshness) |
| `GET /v1/admin/jobs/runs` | Recent job-run log (`?limit=`) |
| `GET /v1/admin/stats` | Platform stats (catalog, coverage, table counts) |
| `GET /v1/admin/quality` | Data-quality findings (out-of-range values, staleness) |
| `GET /v1/admin/health` | Per-job health vs. each job's freshness SLA (`problems` is the actionable list) |

```bash
curl -X POST https://api.findata.example/v1/admin/keys \
  -H "X-Admin-Token: $ADMIN_TOKEN" -H 'content-type: application/json' \
  -d '{"email":"customer@example.com","plan":"pro"}'
```

An ops **dashboard** (stats + jobs + quality) is served as HTML at
[`/dashboard`](/dashboard).

---

## Billing

`POST /v1/billing/webhook` receives Stripe subscription events (signature-verified
with `STRIPE_WEBHOOK_SECRET`) and adjusts a customer's key plan automatically:
`checkout.session.completed` → upgrade, `customer.subscription.deleted` →
downgrade to free. Configure a Stripe Payment Link per plan with `metadata.plan`
set; no checkout code is required. Returns 503 when billing is not configured.
