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

| Plan  | Requests / day | History window | Price feeds |
|-------|----------------|----------------|-------------|
| free  | 100            | last 1 year    | licensed sources only |
| pro   | 10,000         | full history   | licensed sources only |

`internal` is a first-party plan, not for sale: it is exempt from the price-feed
licence filter because our own products are covered by the internal-use terms a
customer is not. See [`docs/sources.md`](sources.md).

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

## Licence and permitted use

You may display, analyse, screen, store and redistribute the data inside your
own product. Three things travel with particular rows, and the API states them
in the response so they cannot be missed:

- **Attribution.** Some sources must be credited wherever their data is shown;
  the response names the credit (for example IEX's, on `/eod` bars from IEX).
- **Withheld sources.** Data held under internal-use terms never reaches a
  customer key; a `license` block says what was withheld and why.
- **No model training on model-derived data.** Rows produced by our document
  classifier (TypeSafe Jev), which today are the 8-K classifications and the
  dilution feed (`/discover/dilution`), carry a `use_restriction`:

  > May not be used to train, fine-tune or distil a machine-learning model, or
  > to build a product that classifies documents in competition with the
  > classifier that produced it. Display, analysis, screening and
  > redistribution inside your own product are permitted.

  The condition comes from the classifier's own licence, which assigns its
  output to us but forbids distillation and competing models, and holds us
  answerable for our customers' use. Accepting this API's terms means
  accepting it. Figures our parsers read from the filings themselves, such as
  guidance, are not model output and carry no such condition.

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

The discover screen (`GET /v1/discover/screen`) rows also carry the issuer `cik`.

### `GET /risk-profile` — returns, volatility, beta, drawdown

`symbols` (comma-separated, ≤ 60), `benchmark` (default `SPY`), optional `against` (adds `corr_6m` to that symbol). IEX closes only, so every plan may receive it; show the `attribution` with it.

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
  ],
  "as_of": {
    "AAPL": { "net_margin": { "dt": "2026-06-27", "period_type": "ttm" },
              "roe": { "dt": "2026-06-27", "period_type": "quarterly" } },
    "MSFT": { "net_margin": { "dt": "2026-06-30", "period_type": "ttm" },
              "roe": { "dt": "2026-06-30", "period_type": "quarterly" } }
  } }
```

Missing cells are `null`. `as_of` gives each non-null cell's date and grid: a
latest value is the trailing year where the metric has one, else the filed
year or quarter, and may be up to 550 days old.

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

| Param    | Type | Default | Notes |
|----------|------|---------|-------|
| `metric` | str  | —       | required; must be a catalog id |
| `period` | str  | *all*   | `quarterly` \| `annual` \| `ttm` \| `daily` \| `snapshot` |

Points are `(dt, value, period_type)`, oldest→newest, clamped to the plan's
history window.

**A metric lives on more than one grid.** Its registry entry declares which —
most fundamentals are computed on both the quarterly and the annual grid, and
the price-derived (Tier 2) metrics land on a `daily` grid instead. Without
`period` you get all of them interleaved, which reads as a company reporting
twice in one quarter. Pass `period` for a single coherent series; every point
carries its own `period_type` either way.

```bash
curl "https://api.findata.example/v1/metrics/AAPL?metric=net_margin&period=quarterly" \
  -H "X-API-Key: $KEY"
```
```json
{ "symbol": "AAPL", "metric": "net_margin",
  "points": [ { "dt": "2025-12-27", "value": 29.28, "period_type": "quarterly" },
              { "dt": "2026-03-28", "value": 26.60, "period_type": "quarterly" } ] }
```

An unknown `period` is a **400**.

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
`filers` counts every filer holding the stock; `portfolio_pct` is the position's
share of the filer's reported holdings, in percent. `shares_prior` is on this
quarter's share basis: 0 is a new position, null a filer that did not report
the prior quarter.

```json
{ "symbol": "AAPL", "period": "2026-06-30", "prior_period": "2026-03-31", "filers": 6210,
  "holders": [ { "name": "VANGUARD GROUP INC", "cik": 102909,
                 "shares": 1300000000.0, "value": 260000000000.0,
                 "portfolio_pct": 5.1, "shares_prior": 1290000000.0 } ] }
```

### `GET /investors` — well-known portfolios, rebuilt from filings

The roster (`src/investors/roster.yaml`) of investors, funds, companies and
politicians with value, holdings and returns, the stocks they bought and sold
together, and politicians' latest trades. Plan `internal` only: the returns use
an internal-use price feed, and officials' reports may not be used commercially.

- `GET /investors/ranking?horizon=1q|6m|ytd|1y|3y|5y&universe=all|known&copied=` ranks managers by the
  return of their reported shares, `from` one day `to` another. `1q` is the quarter the filings cover. `copied` holds each filing from 45 days after
  its quarter instead of from the quarter's last day.
- `GET /investors/stock/{symbol}`: who of the 50 best managers over the last quarter, six months, one, three and five years and of
  the roster owns a stock, the share of their portfolio and what they did last quarter. All of a
  company's share classes count. `best` is null for a stock no filing reports.
- `GET /investors/{id}`: one portfolio. `id` is a roster id or `cik-<number>`.
- `GET /investors/{id}/moves?period=YYYY-MM-DD`: what changed in one quarter.

### `GET /eod/{symbol}` — end-of-day price bars

Requires `from` and `to` (YYYY-MM-DD); clamped to the plan's history window.

**Licensing.** Bars are filtered to the price feeds your key is licensed to
receive. Some of what we hold is under an internal-use-only vendor licence and
backs our own products; those rows are withheld from customer keys. When that
happens the response carries a `license` block, so an empty series is never
ambiguous:

```json
{ "symbol": "AAPL", "bars": [],
  "license": { "withheld_rows": 412,
               "reason": "source not licensed for redistribution",
               "servable_sources": [] } }
```

The `license` field is absent when nothing was withheld.

```bash
curl "https://api.findata.example/v1/eod/AAPL?from=2026-01-01&to=2026-03-31" -H "X-API-Key: $KEY"
```
```json
{ "symbol": "AAPL", "bars": [ { "dt": "2026-01-02", "open": 210.0, "high": 212.5,
  "low": 209.1, "close": 211.8, "volume": 45000000.0, "adj_close": 211.3 } ] }
```

### `GET /events/{symbol}` — material events from Form 8-K

The events a company was legally obliged to announce, newest first, named in the
SEC's own wording rather than paraphrased.

```json
{ "symbol": "LOW", "events": [
  { "filed": "2026-09-02", "period": "2026-09-01",
    "accepted_at": "2026-09-02 07:03:51",
    "items": "Departure of Directors or Certain Officers; Election of Directors",
    "url": "https://www.sec.gov/Archives/edgar/data/60667/.../-index.htm" } ] }
```

One row per filing, not per item: an 8-K is a single event that may cite several
triggers. `period` is the date of the event, which can precede the filing.

This is not a news feed and does not replace one — it is the filings-derived
analogue, and unlike a newswire it carries no licence.

### `GET /insider-transactions/{symbol}` — Section 16 filings

Insider buys, sales, grants and exercises from the SEC's own Form 3/4/5 data
sets. `limit` defaults to 100 (≤ 1000).

```json
{ "symbol": "NVDA", "transactions": [
  { "txn_date": "2026-03-20", "insider_name": "Kress Colette",
    "insider_role": "EVP & Chief Financial Officer", "code": "S",
    "shares": 18020, "price": 175.78, "value": 3167555.6, "filed": "2026-03-24",
    "ownership": "D" } ] }
```

`ownership` is D (direct) or I (indirect); blank for rows loaded before
December 2026. Two trades of the same day, code, shares and price held one
directly and one indirectly are two rows.

`code` is the Section 16 transaction code — P purchase, S sale, A grant, M
option exercise, F tax withholding, G gift. Only P and S are decisions; the rest
are compensation mechanics, and the derived metrics filter accordingly. `price`
is absent where the filing reports none (a gift has no price) or where the
reported figure was not a share price.

### `GET /symbols` — the tradable universe

Operating companies from their own SEC submissions, plus fund share classes from
the SEC's ticker file. Public domain, so unlike a vendor listing feed it may be
redistributed.

| Param        | Type | Default | Notes |
|--------------|------|---------|-------|
| `exchange`   | str  | —       | `Nasdaq` \| `NYSE` \| `OTC` \| `CBOE` |
| `asset_type` | str  | —       | comma-separated subset of `Stock,ETF,Fund` |
| `limit`      | int  | 50000   | ≤ 100000 |

```json
{ "count": 15510, "symbols": [
  { "symbol": "QQQ", "name": "Invesco QQQ Trust, Series 1",
    "exchange": "Nasdaq", "asset_type": "ETF" } ] }
```

A symbol present in both lineages is merged, not listed twice — Invesco's QQQ
trust files submissions *and* is a fund share class. Funds carry no exchange: a
share class is not listed on one.

### `GET /etf-holdings/{symbol}` — a fund's portfolio

Equity holdings from the fund's own Form N-PORT filing, largest first. Accepts an
ETF ticker or a mutual-fund one — both name a share class of a series, and the
series is the portfolio.

```json
{ "symbol": "IVV", "fund_name": "iShares Core S&P 500 ETF", "period_end": "2026-03-31",
  "holdings": [ { "ticker": "NVDA", "issuer": "NVIDIA Corp.", "cusip": "67066G104",
                  "shares": 158000000, "value": 54500000000, "pct": 7.56 } ] }
```

`pct` is percent of the fund's net assets. Equity positions only: a fund's bond
and derivative holdings are real but answer a different question.

### `GET /etf-exposure/{symbol}` — which funds hold a stock

The inverse, largest position first. A fund is named by its exchange-traded share
class where it has one.

```json
{ "symbol": "AAPL",
  "funds": [ { "fund_ticker": "VTI", "fund_name": "VANGUARD TOTAL STOCK MARKET INDEX",
               "value": 118320000000, "pct": 5.94, "period_end": "2026-03-31" } ] }
```

### `GET /price-marks/{symbol}` — quarter-end prices from filings

One closing price per reporting date, derived from filings: each holding reports
a market value and a share count for the same date, so their ratio is that
filer's arithmetic on the close, and the median across filers recovers it. 13F
supplies fiscal quarter ends (`source: sec_13f`, thousands of filers) and N-PORT
the months between (`source: sec_nport`, funds report monthly).

```json
{ "symbol": "AAPL", "adjusted": false,
  "marks": [ { "dt": "2026-03-31", "close": 253.79, "filers": 6012,
               "source": "sec_13f" } ] }
```

Public domain, so unlike `/v1/eod` this is available on every plan. `filers` is
how many filings the median was taken over — a mark is only published where
enough of them agree.

**`adjusted` is always false.** These are prices as traded, never adjusted
backwards through later splits, so they sit correctly beside the share counts and
earnings reported for the same quarter.

### `GET /management/{symbol}` — who runs the company
The officers named in its insider filings (with a freely licensed photo and its
credit where Wikimedia Commons has one), a year of insider trades, revenue
against the company's own forecasts, the cash it returned, employee turnover and
the latest filings on changes of leadership. A photo's `credit` and `license`
must be shown with it.

### `GET /revenue-breakdown/{symbol}` — what revenue is made of

Revenue by `segment`, `product` and `geography`, and the single customers above
a tenth of it, for the latest `quarter`, `year_to_date` and fiscal `year`, with
up to eight `quarters`. From each 10-K, 10-Q and 20-F's own XBRL. A split appears
only when its parts add up to the revenue reported; `other` is what they leave
out. `business` names the split that says more about the company. Growth is
measured inside one filing, so redrawn segments compare on the new lines. The
fiscal fourth quarter is the year less its first nine months.

### `POST /ai/refresh/{symbol}` — read what is new about one company with AI

Internal keys only (403 otherwise). The only way this service spends on Claude or
Jev: the app calls it when a person presses "Analyze with AI", or "Compare with AI"
with `?only=markets`. Steps: `markets` (revenue lines to the shared market list),
`laws` (new laws and rules, then the company's report against them), `filings`
(8-Ks under catch-all items: event, securities, guidance), `foreign_reports`
(6-Ks code cannot read alone). Each reads only what no earlier run has read and
stores the answer for everyone. Returns `steps` (things newly read), `failed`, and
`cost_usd`. It can take minutes.

### `GET /compare-overlap` — how much 2 to 8 companies overlap

`?symbols=A,B,...` (2 to 8 distinct tickers, else 422). For each company: the
markets its latest annual product (or segment) split earns in, on one shared
market list (`markets` as share and US dollars, null without an exchange rate;
`split_kind` is `whole` when the filing splits nothing and all revenue is in one
market), its regions, the fiscal period
end, and a `status`:

- `mapped`: every revenue line of the current split has a market.
- `no_segment_data`: no annual revenue, or the filing gives no split and its
  revenue spans several markets.
- `unmapped`: some line has no market yet. Matching them takes a model, so it waits
  for someone to press "Compare with AI" or "Analyze with AI" (below), and the
  answer is not cached meanwhile.

For each pair: markets and regions overlap (`low` is certainly shared, `value`
the most it could be; they differ, with `upper_bound`, where an Unsplit line, a
broad region or "Other" may or may not be shared), institutions holding both in
the latest quarter both have 13F filers for, a year's daily-return correlation
from IEX closes (hence `attribution` and `attribution_url`), whether either
names the other a competitor (`named`; one way is null when that company has no
rows in the latest `named_competitors` build), ETFs holding both, and how alike their business
descriptions read. Companies and pairs come in symbol order whatever order was
asked. Answers without an unmapped company are cached 10 minutes.

### `GET /policy/{symbol}` — laws and rules that reach a company's sales

Bills both chambers have passed, laws, rules and presidential actions, with where each stands
(`stage`, from the official record) and what it does to this company:

- `status`: `in_force` or `pending` when `revenue_at_risk` counts; otherwise `in_figures`, `helps`,
  `mixed`, `cost`, `unsized` or `no_effect`, and it is 0.
- `sized`: `filed` when the company states the size, `judged` when a model read it from the company's
  words. A judged size is an opinion: use it as a caution, not as an estimate.
- `company_quote` and `filing_url`: the words it rests on.
- `country_risk`: the Caldara and Iacoviello geopolitical risk index for the countries the company
  sells to, as a percentile of the last 20 years. Context only.

US measures only. A company nothing reaches returns empty lists. Updated daily.

### `GET /short-interest/{symbol}` — semi-monthly short interest

Consolidated FINRA short interest for exchange-listed and OTC securities, newest
settlement first. Points carry `short_interest`, `avg_daily_volume` and
`days_to_cover`.

```json
{ "symbol": "GME", "attribution": "Source: FINRA",
  "points": [ { "settlement_date": "2026-08-14", "short_interest": 54036583,
                "avg_daily_volume": 10171317, "days_to_cover": 5.31 } ] }
```

**Not available on `free` or `pro`** — a **403**. FINRA's Equity Data terms permit
redistribution for non-commercial use only and forbid charging an end user for
it, so this dataset backs first-party products alone. Wherever it is displayed,
FINRA must be named as the source; the `attribution` field carries the required
wording.

### `GET /market/fear-greed` — the market-wide Fear & Greed Index

Six signals, each scored as a percentile (0 fear, 100 greed) of its own previous
756 sessions, at least 252, and averaged: the S&P 500 vs its 125-day average,
52-week highs minus lows, the share of stocks above their 200-day average, the
VIX vs its 50-day average, put/call open interest, and SPY's 20-day return minus
IEF's. Labels: Extreme Fear below 25, Fear below 45, Neutral below 56, Greed
below 76, Extreme Greed. `confidence` is the share of the six that reported, and
`missing` names the rest.

| Param | Default | |
|---|---|---|
| `days` | 400 | History window, at most 4000 |
| `gspc`, `vix`, `spy`, `ief` | — | Live levels: today's momentum, VIX and safe-haven signals are recomputed from them (`live: true`). Ignored on a weekend. |

```json
{ "dt": "2026-10-21", "score": 63.4, "label": "Greed", "confidence": 83.3, "live": false,
  "components": [ { "key": "momentum_125d", "label": "S&P 500 vs 125-day average",
                    "family": "market", "raw": 0.041, "score": 78.2, "observations": 756,
                    "explanation": "How far the S&P 500 is above or below its average of the last 125 sessions." } ],
  "missing": ["Put/call open interest (only 22 sessions of history)"],
  "history": [ { "dt": "2026-10-21", "score": 63.4, "label": "Greed" } ],
  "notes": ["Breadth and strength before 2024 use today's listed stocks, so they overstate survivors."],
  "redistributable": false, "use_restriction": null }
```

A request whose live levels are all unusable (zero, negative, missing) returns the
stored reading with `live: false`. Live levels are not checked against the NYSE
holiday calendar: send them only while the market is open.

**Internal plans only** — a **403** otherwise. The inputs are vendor EOD bars and
Cboe delayed quotes, neither of which may be redistributed.

### `GET /news/{symbol}`, `/news/market`, `/news/macro` — the news feed

Three endpoints over one item store: SEC filings, earnings releases, scheduled
and released macro data, geopolitical stories, and company coverage. An item is
a short title and summary written from facts (never a publisher's headline,
snippet or text), the source `links` (url and domain only), and an `importance`.

- `GET /news/{symbol}?limit=50&resellable=false` (limit max 200): for a company, `why` (what moved it
  in the market's latest session, with `sentences` each citing item ids), the
  latest `earnings_comment`, and its `items`; the day's macro items are merged in
  when the S&P 500 moved at least 1% that session. For a fund (`kind: "fund"`),
  a one-line `fund_line`, that day's macro and the last 24 hours' top geopolitical
  stories, with no coverage. A symbol with no news returns an empty page, not 404.
- `GET /news/market?resellable=false`: `session`, the top 5 `gainers` and `losers` (funds excluded)
  each with its `ret` and `why` (filter on `why.large` for the large moves only), today's and the next session's `macro`, and the top 3 `geo`
  stories of the last 24 hours.
- `GET /news/macro?from=&to=`: macro releases between two dates, inclusive; the
  default window is 14 days from today, at most 400 days, else `422`.

Item `author` says who wrote the text: `model` and `template` mean Equifolio-written
text over the cited facts, `sec` means the SEC's own item wording. `why` and
`earnings_comment` carry `author: "equifolio"`.
An `earnings_comment` on a quarter that ended more than 120 days before today
(New York) ends with "These figures are more than 120 days old."

Macro items carry `status` (`scheduled` or `released`) and, once released,
`figures`.

Times (`occurred_at`, `links[].at`) are UTC, in ISO 8601 with a `Z` suffix
(`2026-10-21T20:05:00Z`).

**`why`.** Each sentence's `cites` are item ids, or `"market"`: our own
comparison of the stock's close with the S&P 500 and the median of its business
peers (no item behind it). `large` is `true` when the move passed the large-move
rule (at least 3% and at least twice the stock's 60-session standard deviation);
a top mover that did not is still listed, with `large: false`. `explained` is
`true` when the sentences give a reason; when nothing in our sources explains the
move, the one sentence says so. A large move is served even before anything is
written: `sentences` is then `[]` and `candidates` lists the items in the
session's window a reason may cite (`{"id", "title"}`, oldest first). `written`
is `true` once a model wrote the sentences, `model` names it and `written_at`
says when (UTC, `Z`; both `null` otherwise; templated sentences, such as the market comparison, are not
`written`). `cited` lists the items the sentences cite (not `"market"`), once each in
first-cited order, as `{"id", "title", "url", "domain"}`; `url` and `domain` are
the item's first link, or `null` when it has none. An id with no item is left out.
A small move with no sentences has `why: null` (the mover is still
ranked).

**Model text is written only on request.** No scheduled job calls a model: a
filing's `summary`, the earnings comment and a why's sentences written by a model
appear only after someone asked for them through the write routes below. One
text per subject is shown to everyone, labelled with its `model`. On an
internal plan, a company page's `writable` lists the tasks a write button may
offer: `"why"` when the served `why` has candidates and is not written, and
`"earnings_comment"` when the latest reported quarter has figures but no
comment. An item has `writable: true` when it is an SEC item with no summary
yet; its `model` and `written_at` name the model that wrote its summary and
when (`null` for none; the item's `author` stays `sec`, for the SEC's title).
`earnings_comment` carries `model`, `written_at` and `latest_quarter` (`false` when a newer
quarter has been filed: the old comment stays under its own quarter). On any
other plan, `writable` is `[]` and every item has `writable: false`; a fund
page's `writable` is always `[]`.

**Withholding.** Move sizes, rankings and fund comparisons are computed from
vendor end-of-day bars (`news_prices`, see [Licence and permitted use](#licence-and-permitted-use)).
On a plan that may not redistribute them, `why`, `fund_line`, `gainers` and
`losers` are `null` and `withheld` names what was left out (`why_it_moved`,
`movers`, `fund_line`). The response is still `200`. Filings, macro, geo and
earnings comments are always served.

`resellable=true` (both `/news/{symbol}` and `/news/market`, default `false`) is for
a caller that serves a resellable audience with an internal key: the response is
exactly what a plan that may not redistribute `news_prices` would get, including
`withheld` and no macro merged by an S&P move. The flag only narrows; it never
widens a plan, and `writable` flags still follow the key's plan.

**Credits.** `credits` lists the attribution each returned source requires (SEC,
BLS, BEA, Federal Reserve, Treasury, GDELT); show it wherever the items appear.
It also includes the SEC line whenever an earnings comment is present. Responses
are cached for 60 seconds; a newly stored text shows at once.

### `POST /news/write/prepare`, `/news/write/accept` — writing news text on request

**Internal plans only** — a **403** otherwise. The app's own model writes the
text; Equifolio prepares the prompt from its facts, then checks and stores the
reply. `task` is `filing_summary` (subject: a news item id from the SEC),
`earnings_comment` (subject: a symbol; its latest reported quarter) or `why`
(subject: a symbol; its large move in the market's latest session).

- `POST /news/write/prepare`, body `{"task", "subject"}`:
  - `200 {"status": "stored", ...}` when a text is already stored (shape below);
  - `200 {"status": "ready", "task", "subject", "prompt", "fingerprint"}`: send
    `prompt` to the model and pass its reply to accept with the `fingerprint`;
  - `404 {"detail": "..."}` when the subject has nothing to write about (the
    message is safe to show);
  - `422` for an unknown task.
- `POST /news/write/accept`, body `{"task", "subject", "fingerprint", "raw", "model"}`
  (`raw` is the model's reply as returned, `model` the name to label it with):
  - `200 {"status": "stored", ...}`: stored now, or the text another accept
    stored first (the first text wins and is returned);
  - `409 {"detail": "stale"}`: the facts changed since prepare; prepare again;
  - `422 {"detail": "rejected", "reasons": [...]}`: the reply failed the checks
    (cited facts, numbers, hedging, no copying) and was not stored;
  - `404` as for prepare (for example a new session has landed), `422` for an
    unknown task.

A stored text is `{"status": "stored", "task", "subject", "text", "sentences",
"model", "written_at", "author": "equifolio"}` (`written_at` is UTC with a `Z`); `sentences` (`{"text", "cites"}`) is
filled for a why only. A why adds `session` and `cited_items`, an earnings
comment `period_end` and `filed`. The news pages show it at once.

---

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
