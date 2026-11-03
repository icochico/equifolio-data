# Macro series in equifolio-data, and what they change in valuations

Date: 2026-11-03. Status: draft for approval.

## 1. Intent

A competitor shows macroeconomic indicators taken from FRED. We excluded FRED
platform-wide in the news-feed spec (2026-10-22). Its terms limit downloads to
personal, non-commercial use without the St. Louis Fed's written consent.
They also forbid storing or caching its content, and forbid using it to
develop AI software. FRED only republishes the agencies' own series, so we
take those series from the agencies directly, as the macro news job already
does.

The user asked for this data to be stored as proper metrics in
equifolio-data, and for it to feed the valuations we already show rather than
a new dashboard surface. Today every valuation embeds a frozen interest rate:

- the DCF discounts at a flat 8%, justified in `fair_value.rs` as "a 4.5%
  risk-free rate plus a 4-5% equity premium";
- options pricing assumes a 4% risk-free rate.

The 10-year Treasury closed at 4.94% on 2026-10-30. None of our numbers
move when rates do.

## 2. Goals, non-goals, anti-goals

**Goals**
1. Store the macro series below in equifolio-data, point-in-time. Each value
   records when it became public; a revision is a new vintage, never an
   overwrite.
2. Serve them from findata, so other code (equifolio-api first) reads rates
   and indicators from one place.
3. Replace the hardcoded rates with live ones where no recalibration is
   needed (§6.1).
4. Give the backtest what it needs to judge a rate-linked DCF. Adopt that
   only if it passes a stated gate (§6.2).

**Non-goals**
- No new dashboard card or tab in this work. The mockups on the canvas are
  shelved.
- No forecasting of macro series, and no macro factor in the ratings.

**Anti-goals** (failure even if it works)
- Any FRED fetch, or any proprietary series: ISM, University of Michigan,
  Conference Board.
- A fair value that jumps when rates move, without the backtest showing that
  makes it better.
- Backtest inputs that use a value before its release date.

## 3. Series and sources

All are public-domain U.S. government data, fetched from the publisher.

| id | Series | Source and endpoint | Frequency | Revised? |
|---|---|---|---|---|
| `ust_par_{1m…30y}` | Treasury par yields, 14 maturities (`BC_1MONTH` … `BC_30YEAR`) | Treasury, `home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml?data=daily_treasury_yield_curve` (by month `field_tdr_date_value_month=YYYYMM`, by year `field_tdr_date_value=YYYY`; from 1990) | Daily | No |
| `ust_real_{5y,7y,10y,20y,30y}` | Treasury real (TIPS) par yields | Same feed, `data=daily_treasury_real_yield_curve` (from 2003) | Daily | No |
| `effr` | Effective federal funds rate | Fed Board H.15 Data Download Program, series `RIFSPFF_N.B` (CSV via `federalreserve.gov/datadownload/Output.aspx`) | Daily | Rarely |
| `fomc_target_lo`, `fomc_target_hi` | FOMC target range | Already parsed from FOMC statements by `news/macro.py`; stored going forward only, with no history backfill. The effective rate already carries the history. *(My call.)* | Per meeting | No |
| `cpi`, `cpi_core`, `cpi_nsa` | CPI-U, all items and core (SA), all items (NSA) | BLS API v2 (`CUSR0000SA0`, `CUSR0000SA0L1E`, `CUUR0000SA0`) | Monthly | Yes |
| `unrate`, `payrolls` | Unemployment rate; nonfarm payrolls | BLS (`LNS14000000`, `CES0000000001`) | Monthly | Yes |
| `ppi_fd`, `jolts_openings` | PPI final demand; job openings | BLS (`WPSFD4`, `JTS000000000000000JOL`) | Monthly | Yes |
| `gdp_real_saar` | Real GDP growth, annualized | BEA NIPA T10101 line 1 | Quarterly | Yes |
| `pce_price`, `pce_core_price` | PCE and core PCE price index | BEA NIPA T20804 lines 1, 25 | Monthly | Yes |
| `retail_sales`, `housing_starts` | Advance retail sales; housing starts | Census EITS API (`/data/timeseries/eits/marts`, `/resconst`). **Needs a free Census API key** (`CENSUS_API_KEY`); without one these two are skipped with one warning, like BEA today | Monthly | Yes |
| `claims_initial` | Initial jobless claims | Department of Labor ETA 539 (`oui.doleta.gov/unemploy/csv/ar539.csv`, state level, summed nationally, NSA) | Weekly | Yes |

The BLS and BEA series are exactly the ones `news/macro.py` already requests,
under the same keys.

**Builder to verify:**
- the H.15 `Output.aspx` parameters for `RIFSPFF_N.B`;
- whether DOL publishes a machine-readable national seasonally adjusted
  claims series. If it doesn't, ship NSA and label it so.

Hosts: `home.treasury.gov`, `www.federalreserve.gov`, `api.bls.gov`,
`apps.bea.gov`, `api.census.gov`, `oui.doleta.gov`. Add them to an
allowed-hosts list for the new module, in the same style as
`tests/test_news_sources_guard.py`. FRED stays forbidden repo-wide; that test
already covers it.

**Credits** in every API response that carries values:
- each agency named;
- BLS's required notice that "BLS.gov cannot vouch for the data or analyses
  derived from these data after the data have been retrieved";
- BEA's existing notice;
- "Source: U.S. Census Bureau";
- no implied endorsement.

## 4. Storage

Two ClickHouse tables, next DDL number in `src/db/clickhouse/ddl/`.

- **`macro_series`**: the catalog, one row per id.
  - Fields: `id`, `name`, `unit` (`percent`, `index`, `thousands`,
    `millions_usd`, `percent_saar`), `frequency` (`D`/`W`/`M`/`Q`), `seasonal`
    (`SA`/`NSA`), `source`, `source_series`, `credit`.
  - Written from a Python constant on each run (the code is the source of
    truth).
- **`macro_observations`**: ReplacingMergeTree on
  `(series_id, period, vintage)`, with
  `ingested_at` as version.
  - Fields: `series_id`, `period` (Date: the day, week end, month start or
    quarter start), `value` (Float64), `released_at` (DateTime UTC: when this
    value became public), `vintage` (Date: `released_at`'s ET date),
    `vintage_known` (UInt8), `ingested_at`.
  - Readers take `FINAL`. "As known on date D" = for each period, the row
    with the greatest `vintage <= D`. "Latest" = greatest vintage.
  - **Backfilled history** comes from APIs that return only today's revised
    values, so its vintages are unknown. Store it with `vintage_known = 0`
    and `released_at` = an estimated visibility date: period end plus the
    series' usual lag. The lag is a constant per series, e.g. CPI ≈ 13 days
    after month end, GDP advance ≈ 28 days after quarter end. Treasury and
    H.15 daily values are final on the day, so their history is exact
    (`vintage_known = 1`, released at 18:00 ET the same day).

## 5. Ingest and serving

### 5.1 Ingest (`src/ingest/macro_series.py`)

- **Pure functions:** one parser per source returns observations; one fetcher
  per source does the network call. The parsers are fixture-tested,
  following the `fx_central_banks.py` pattern.
- **BLS and BEA:** when `news:macro` releases an item, the same payload is
  also parsed into observations, so the agency is not called a second time.
  `released_at` is the item's release time and `vintage_known` is 1.
- **New scheduler jobs:**
  - `ingest:treasury-curve`: weekdays 22:30 UTC, current month;
  - `ingest:h15`: weekdays 22:30 UTC;
  - `ingest:census`: daily 14:00 UTC; picks up whatever is new;
  - `ingest:claims`: Thursdays 13:00 UTC.
- **Missed-release catch-up job, `ingest:macro-catchup`:** daily, re-reads the
  last 3 months of every BLS/BEA series and writes any value or revision not
  already stored. When it isn't sure of the release time, it stores
  `vintage_known = 0`.
  - Why it's needed: the news job only tries a release within its six-hour
    window and then gives up, which is how the 2026-10-29 GDP and PCE
    releases stayed "scheduled". They parse fine today (GDP +3.4% Q3, PCE
    +0.5% m/m Sept).
  - The catch-up job does not change the news item. Re-opening stale news
    items is a separate fix, out of scope here, but noted.
- **One-time backfill CLI:**
  `python -m src.ingest.macro_series backfill 2014-01-01`. It loads Treasury
  from 1990, real yields from 2003, and everything else from 2014. BLS v2
  allows 20 years per request.
- **Scheduler deploy:** new jobs mean a scheduler image rebuild. That needs
  the user's approval and coordination with equifolio-49, per the standing
  rules.

### 5.2 API (findata)

- `GET /v1/macro`: per series, the latest value and its period,
  `released_at`, the change vs. the prior period and vs. a year earlier, the
  next scheduled release (from the macro calendar where one exists), and
  credits.
- `GET /v1/macro/series/{id}?from=&to=&as_of=`: history. `as_of` applies the
  vintage rule for point-in-time reads.
- `GET /v1/macro/rates?as_of=`: the rates valuations need in one call:
  `rf_3m` (`ust_par_3m`), `rf_10y`, `real_10y`, `breakeven_10y`
  (`ust_par_10y − ust_real_10y`), `effr`, each with its date. The latest
  value on or before `as_of` counts; values older than 7 calendar days
  return null.
- MCP: one `macro_rates` tool mirroring `/v1/macro/rates`, if it's trivial.
  Otherwise skip it.

## 6. Valuations

### 6.1 Without recalibration (ships with the data)

- **Options pricing:** `black_scholes.rs` takes `rf_3m` from
  `/v1/macro/rates` (cached 1 hour) instead of `RISK_FREE = 0.04`. If the
  call fails it falls back to 0.04, with the response's `assumptions` saying
  which rate was used.
- **Portfolio risk** (`portfolio_analytics.rs`): the risk-free return over
  the window becomes the average of daily `rf_3m` over it, compounded. SGOV
  remains the fallback. Expected difference ≈ SGOV's 0.09% fee: small, but
  the number then means what it says.
- **Valuation Index** (market-snapshot spec, phase 3): its 10-year TIPS input
  comes from `ust_real_10y`, Treasury's own real yield. Its GDP input comes
  from `gdp_nominal`: add BEA T10105 line 1 (nominal GDP, $ bn, SAAR) to the
  series list for this. This unblocks the phase; building the index itself
  stays in that spec.

### 6.2 Rate-linked DCF: backtest first, ship only on a pass

This step builds the experiment, not the switch.

- **Inputs:** `FairValueInputs` gains `rf_10y: Option<f64>`.
  - Live: the API fills it from `/v1/macro/rates`.
  - Backtest: `scripts/fv_backtest.py build` fills it per quarter end, using
    the vintage rule (Treasury daily, exact).
- **Discount rate:** `discount_rate()` becomes `discount_rate(inputs)`.
  - With knob `FV_X_RATE_LINKED > 0` and `rf_10y` present:
    `rf_10y + FV_X_ERP`, clamped to [6%, 11%].
  - Otherwise 8%, exactly as today.
  - Production sets no knob, so live fair values do not change in this work.
- **Terminal growth:** a second knob, `FV_X_TERMINAL_FROM_BREAKEVEN`, sets
  terminal growth to `breakeven_10y` clamped to [1.5%, 3.0%]. Requires adding
  `breakeven_10y` to the inputs.
- **IPO valuation:** `ipo_valuation.rs` calls the same function, so it
  follows automatically.
- **Experiment:** three configurations over the backtest's quarter-end
  dates in calendar years 2018–2025:
  - **A:** the flat 8%, the baseline;
  - **B:** the rate link;
  - **C:** the rate link plus breakeven terminal growth.

  B and C each get their own premium, fitted so that the median
  DCF ÷ price across the whole sample is 1.0 ± 0.03, the way the 8% was
  fitted. B and C are each compared against A. *(My call: C is tested only
  on top of B, since breakeven growth without a moving rate has no case of
  its own.)*
  1. **Ranking:** the 12-month excess-return IC is no more than 0.002 below
     A's.
  2. **Calibration through rate moves:** take the median DCF ÷ price for
     each calendar year, then the mean absolute distance of those eight
     yearly medians from 1.0. It must be lower than A's. 2020 (rates near 0)
     and 2023 (10-year near 5%) are the years to watch, and the report shows
     all eight. *(My call on the measure.)*
  3. **Track record:** for each verdict bucket, the three-year excess return
     from `track-record` is within 1 percentage point of A's. Bucket order
     (undervalued > fair > overvalued) stays the same. *(My call on the
     tolerance.)*

  A configuration that passes all three is a candidate. If both pass, the
  report recommends the one with the lower calibration error.
- **Write-up:** results go in a short report in
  `equifolio-api/docs/superpowers/` with the numbers.
- **The switch:** turning the rate link on in production (and
  re-materializing stored fair values) is a separate decision for the user,
  made on that report.

Out of scope: the 8% `ROIC_HURDLE` in the quality rating. It ranks
companies against each other, so moving it for all of them at once changes
no order.

## 7. Prerequisites and coordination

- **What approving this spec covers:** building and testing the work on
  branches, then merging locally. Separately, after that, one go-ahead from
  the user covers all four of these, coordinated with equifolio-49:
  - the backfill write into the shared ClickHouse (new tables only);
  - the findata API and scheduler rebuild;
  - the equifolio-api deploy on `:3001`. §6.1 changes live numbers there:
    options prices, portfolio Sharpe, cash yield and Monte Carlo drift.

  *(My call, matching how earlier work in this repo was deployed.)*
- **The backtest reads the production ClickHouse.** `fv_backtest.py`
  defaults to `BACKTEST_CH_HOST=localhost`, which is the production
  instance. So §6.2's experiment can run only after the backfill. It reads
  `macro_observations` directly and needs no separate load step.
- equifolio-49's rules apply:
  - no scheduler rebuild or restart, and no materialize, without the user's
    approval;
  - message equifolio-49 before touching shared containers or servers.
- `eod_bars` / Yahoo stay internal-only. Nothing here uses them.

## 8. Testing

- Parser fixtures per source, using real responses saved under
  `tests/fixtures/macro/`, including missing values ("N/A", "." and blank)
  and a revision.
- Vintage rule: an as-of read before a revision returns the first value;
  after it, the revised one.
- `/v1/macro/rates`: a stale value (more than 7 days old) is null, and the
  breakeven is computed only when both legs share a date.
- Host guard for the new module; FRED stays absent repo-wide.
- equifolio-api:
  - `discount_rate` is 8% with no knob;
  - it's linked and clamped with the knob;
  - the Black-Scholes fallback works when findata is down.

## 9. Left to the builder

- Internal module layout, job minute offsets, the exact lag constants (within
  the rule in §4), and how history is chunked.
- Whether `ingest:census` and `ingest:claims` parse release calendars or just
  poll. Polling is fine.
