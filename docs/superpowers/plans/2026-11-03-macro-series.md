# Macro Series Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Store U.S. macro series point-in-time in equifolio-data, serve them, feed live rates into options pricing and portfolio risk, and build (not switch on) a rate-linked DCF experiment with its gate.

**Architecture:**
- **equifolio-data:**
  - A new module `src/ingest/macro_series.py`: pure parsers per source, thin fetchers, and writers into two ClickHouse tables.
  - BLS/BEA observations piggyback on `news/macro.py`'s release fetch; a daily catch-up job covers misses.
  - findata serves `/v1/macro`, `/v1/macro/series/{id}` and `/v1/macro/rates`.
- **equifolio-api:**
  - Reads `/v1/macro/rates` (cached 1 h) for Black-Scholes and the fair value inputs, and the 3-month series for portfolio risk.
  - The fair value gains knob-gated rate linking; the default stays exactly 8%.
- **Backtest:** `scripts/fv_backtest.py` gains point-in-time rates and a `rate-gate` command.

**Tech Stack:**
- equifolio-data: Python 3, FastAPI, ClickHouse (`clickhouse_connect`), httpx, pytest. Repo `equifolio-data`, worktree `../equifolio-data-macro`, branch `feat/macro-series`.
- equifolio-api: Rust/Axum, moka, cargo test. Repo `equifolio-api`, new worktree `../equifolio-api-macro`, branch `feat/macro-rates`.

**Spec:** `docs/superpowers/specs/2026-11-03-macro-series-design.md` (equifolio-data). Section numbers below (§) refer to it.

## Global Constraints

- **No FRED:**
  - no code names `fred.stlouisfed.org` or `api.stlouisfed.org`;
  - `tests/test_news_sources_guard.py::test_no_code_anywhere_names_an_excluded_source` must stay green;
  - no ISM, University of Michigan or Conference Board series.
- **Allowed hosts for the new module:** `home.treasury.gov`, `www.federalreserve.gov`, `api.bls.gov`, `apps.bea.gov`, `api.census.gov`, `oui.doleta.gov`.
- **Point-in-time:**
  - every observation carries `released_at` (UTC) and `vintage` (its ET date);
  - a revision is a new row, never an overwrite;
  - an as-of read takes, per period, the greatest `vintage <= as_of`.
- **Backfilled history** from latest-only APIs: `vintage_known = 0`, with `released_at` = period end + the series' lag constant. Treasury and H.15 daily: `vintage_known = 1`, released 18:00 ET the same day.
- **Units:**
  - Stored values are as the agency publishes them: Treasury and H.15 yields in percent (4.94), indexes as index levels, payrolls in thousands, GDP growth in percent SAAR.
  - `/v1/macro/rates` returns **fractions** (0.0494), because equifolio-api works in fractions.
- **Staleness:** `/v1/macro/rates` returns null for a value more than 7 calendar days older than `as_of`. `breakeven_10y` exists only when `ust_par_10y` and `ust_real_10y` share a date.
- **Credits** in every macro response:
  - agency names;
  - BLS's notice, verbatim: "BLS.gov cannot vouch for the data or analyses derived from these data after the data have been retrieved";
  - BEA's existing notice;
  - "Source: U.S. Census Bureau";
  - no implied endorsement.
- **Fair value default:**
  - `discount_rate` returns exactly 0.08, and terminal growth stays exactly 0.025, unless the `FV_X_RATE_LINKED` / `FV_X_TERMINAL_FROM_BREAKEVEN` env knobs are set;
  - rate-linked: `rf_10y + FV_X_ERP`, clamped to [0.06, 0.11];
  - breakeven terminal growth is clamped to [0.015, 0.030].
- **Black-Scholes fallback:** 0.04 when findata is unreachable or `rf_3m` is null.
- **Repo conventions:**
  - one commit per change, ending `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`;
  - equifolio-data tests: `../equifolio-data/.venv/bin/python -m pytest -q`;
  - equifolio-api: `cargo test`;
  - ts-rs bindings are committed in `equifolio-api/bindings/` when a `#[ts(export)]` type changes.
- **Out of scope:**
  - no deploy, scheduler rebuild, backfill run against the shared ClickHouse, or backtest run. Those wait for the user's go-ahead (§7);
  - never read `.env`.

## Review Focus

1. **A Treasury day with a blank maturity** (the 1.5-month column before it existed, or a holiday row with empty fields): the parser skips that maturity and keeps the others. Pinned in Task 2.
2. **BLS values "-" or footnote-only, and BEA values with thousands commas:** skipped and parsed, respectively, never written as 0. Pinned in Task 4.
3. **A release revised after first publication:** the catch-up job writes a new vintage only when the value differs from the latest stored vintage, so an unchanged re-read writes nothing. Pinned in Task 6.
4. **`/v1/macro/rates` on a date with no row for that exact day** (weekend, holiday): the last value on or before it is used, unless it is more than 7 days old. Pinned in Task 8.
5. **equifolio-api with findata down:** options pricing still returns greeks at 0.04 and says so. The fair value is computed at 8% exactly as today. Pinned in Tasks 11 and 13.

---

## Part A — equifolio-data (worktree `../equifolio-data-macro`)

### Task 1: Tables, catalog and the vintage rule

**Files:**
- Create: `src/db/clickhouse/ddl/056_macro.sql`
- Create: `src/ingest/macro_series.py`
- Test: `tests/test_macro_series.py`

**Interfaces:**
- Produces:
  - `SERIES: dict[str, Series]`, where `Series` is a frozen dataclass: `id, name, unit, frequency ("D"|"W"|"M"|"Q"), seasonal ("SA"|"NSA"), source ("treasury"|"fed"|"bls"|"bea"|"census"|"dol"), source_series: str, lag_days: int`.
  - `Obs`, a frozen dataclass: `series_id: str, period: date, value: float, released_at: datetime (naive UTC), vintage_known: bool`. Property `vintage -> date` = `released_at` converted to its America/New_York date.
  - `catalog_rows() -> list[tuple]`.
  - `write_observations(ch, obs: list[Obs]) -> int`.
  - `sync_catalog(ch) -> int`.
  - `pick_vintage(rows: list[tuple[date, date, float]], as_of: date | None) -> dict[date, float]`. Rows are (period, vintage, value). `as_of=None` means latest.
  - `estimated_release(series_id, period) -> datetime`: period end + `lag_days`, at 08:30 ET as naive UTC. Period end is month end for M, quarter end for Q, the period itself for D/W.

- [ ] **Step 1: Write the failing tests**

```python
def test_series_ids_are_unique_and_cover_the_spec():
    ids = set(ms.SERIES)
    for i in ("ust_par_1m", "ust_par_3m", "ust_par_10y", "ust_par_30y", "ust_real_10y", "effr",
              "fomc_target_lo", "fomc_target_hi", "cpi", "cpi_core", "cpi_nsa", "unrate", "payrolls",
              "ppi_fd", "jolts_openings", "gdp_real_saar", "gdp_nominal", "pce_price",
              "pce_core_price", "retail_sales", "housing_starts", "claims_initial"):
        assert i in ids
    assert len([i for i in ids if i.startswith("ust_par_")]) == 14
    assert {i for i in ids if i.startswith("ust_real_")} == {f"ust_real_{m}" for m in ("5y", "7y", "10y", "20y", "30y")}

def test_pick_vintage_before_and_after_a_revision():
    rows = [(date(2026, 9, 1), date(2026, 10, 15), 3.0), (date(2026, 9, 1), date(2026, 11, 14), 3.1)]
    assert ms.pick_vintage(rows, date(2026, 11, 1)) == {date(2026, 9, 1): 3.0}
    assert ms.pick_vintage(rows, None) == {date(2026, 9, 1): 3.1}
    assert ms.pick_vintage(rows, date(2026, 10, 1)) == {}

def test_vintage_is_the_eastern_date():
    o = ms.Obs("cpi", date(2026, 9, 1), 3.0, datetime(2026, 10, 16, 2, 0), True)
    assert o.vintage == date(2026, 10, 15)

def test_estimated_release_for_a_monthly_series():
    # CPI lag 13 days after month end, 08:30 ET (EDT, UTC-4) -> 12:30 UTC
    assert ms.estimated_release("cpi", date(2026, 9, 1)) == datetime(2026, 10, 13, 12, 30)
```

- [ ] **Step 2: Run them, expect FAIL** (`ModuleNotFoundError: src.ingest.macro_series`)

Run: `../equifolio-data/.venv/bin/python -m pytest -q tests/test_macro_series.py`

- [ ] **Step 3: Implement**
  - **`056_macro.sql`:**
    - `macro_series (id String, name String, unit LowCardinality(String), frequency LowCardinality(String), seasonal LowCardinality(String), source LowCardinality(String), source_series String, credit String, ingested_at DateTime DEFAULT now()) ENGINE = ReplacingMergeTree(ingested_at) ORDER BY id`.
    - `macro_observations (series_id LowCardinality(String), period Date, vintage Date, value Float64, released_at DateTime, vintage_known UInt8, ingested_at DateTime DEFAULT now()) ENGINE = ReplacingMergeTree(ingested_at) ORDER BY (series_id, period, vintage)`.
    - `CREATE TABLE IF NOT EXISTS`, with a header comment citing spec §4.
  - **`SERIES`**, per the table in spec §3:
    - Lag constants: `cpi`/`cpi_core`/`cpi_nsa` 13, `unrate`/`payrolls` 5, `ppi_fd` 14, `jolts_openings` 35, `gdp_real_saar`/`gdp_nominal` 28 (from quarter end), `pce_price`/`pce_core_price` 28, `retail_sales` 15, `housing_starts` 17, `claims_initial` 5, daily series 0.
    - `gdp_nominal` is BEA T10105 line 1, unit `billions_usd_saar`.
  - **`credit`** per source: the strings in Global Constraints. Treasury: "Source: U.S. Department of the Treasury". Fed: "Source: Board of Governors of the Federal Reserve System". DOL: "Source: U.S. Department of Labor, Employment and Training Administration".

- [ ] **Step 4: Run, expect PASS.** Also run `tests/test_migrate*.py` (the DDL discovery tests) and expect PASS.

- [ ] **Step 5: Commit** `feat(macro): series catalog, observation tables and the vintage rule`

### Task 2: Treasury yield curves

**Files:**
- Modify: `src/ingest/macro_series.py`
- Create: `tests/fixtures/macro/treasury_par_202610.xml`, `tests/fixtures/macro/treasury_real_202610.xml`. Trimmed real feed shape: 3 entries, one with a blank `BC_1_5MONTH`.
- Test: `tests/test_macro_series.py`

**Interfaces:**
- Produces:
  - `TREASURY_XML = "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml"`.
  - `parse_treasury(xml: str, real: bool) -> list[Obs]`.
  - `fetch_treasury_month(yyyymm: str, real: bool, fetch=httpx_get) -> list[Obs]`.
  - `fetch_treasury_year(year: int, real: bool, fetch=httpx_get) -> list[Obs]`.
- Fields:
  - Nominal: `d:NEW_DATE` and `d:BC_1MONTH, BC_1_5MONTH, BC_2MONTH, BC_3MONTH, BC_4MONTH, BC_6MONTH, BC_1YEAR, BC_2YEAR, BC_3YEAR, BC_5YEAR, BC_7YEAR, BC_10YEAR, BC_20YEAR, BC_30YEAR` → `ust_par_{1m,1_5m,2m,3m,4m,6m,1y,2y,3y,5y,7y,10y,20y,30y}`.
  - Real: `TC_5YEAR … TC_30YEAR` → `ust_real_*`. **Verify the real feed's element names against the live response when saving the fixture.**
  - Query params: `data=daily_treasury_yield_curve` or `daily_treasury_real_yield_curve`, with `field_tdr_date_value_month=YYYYMM` or `field_tdr_date_value=YYYY`.
  - `released_at` = the date at 18:00 America/New_York, as naive UTC. `vintage_known=True`.

- [ ] **Step 1: Failing tests**

```python
def test_treasury_par_parses_every_maturity_and_skips_blanks():
    obs = ms.parse_treasury(FIX("treasury_par_202610.xml"), real=False)
    last = {o.series_id: o.value for o in obs if o.period == date(2026, 10, 30)}
    assert last["ust_par_10y"] == 4.94 and last["ust_par_3m"] == 4.16 and last["ust_par_30y"] == 5.31
    blank_day = [o for o in obs if o.period == BLANK_DAY]
    assert "ust_par_1_5m" not in {o.series_id for o in blank_day} and len(blank_day) == 13
    assert all(o.vintage_known and o.released_at.hour == 22 for o in obs)  # 18:00 EDT

def test_treasury_real_parses_the_10_year():
    obs = ms.parse_treasury(FIX("treasury_real_202610.xml"), real=True)
    assert any(o.series_id == "ust_real_10y" for o in obs)
```

(`BLANK_DAY` is the fixture entry whose `BC_1_5MONTH` is emptied by hand; the October 2026 values come from the live feed: 10y 4.94, 3m 4.16, 30y 5.31 on 2026-10-30.)

- [ ] **Step 2: Run, expect FAIL** (`AttributeError: parse_treasury`)
- [ ] **Step 3: Implement** with `xml.etree.ElementTree`, matching namespaced names by local name. A blank or non-numeric value is skipped.
- [ ] **Step 4: Run, expect PASS**
- [ ] **Step 5: Commit** `feat(macro): Treasury nominal and real par yield curves`

### Task 3: Effective fed funds (H.15)

**Files:**
- Modify: `src/ingest/macro_series.py`
- Create: `tests/fixtures/macro/h15_effr.csv`
- Test: `tests/test_macro_series.py`

**Interfaces:**
- Produces:
  - `H15_DDP = "https://www.federalreserve.gov/datadownload/Output.aspx"`.
  - `parse_h15_csv(text: str, series_id: str = "effr") -> list[Obs]`.
  - `fetch_effr(start: date, end: date, fetch=httpx_get) -> list[Obs]`.
- **Verify the `Output.aspx` parameters for `RIFSPFF_N.B` live when saving the fixture** (spec §3). The DDP CSV has about 5 header lines (series description, unit, multiplier, identifier, "Time Period"), then `YYYY-MM-DD,value`. "ND" or blank means no data. `released_at` = date 18:00 ET, `vintage_known=True`.

- [ ] **Step 1: Failing test**

```python
def test_h15_csv_skips_headers_and_no_data():
    obs = ms.parse_h15_csv(FIX("h15_effr.csv"))
    assert obs and all(o.series_id == "effr" for o in obs)
    assert ND_DAY not in {o.period for o in obs}
```

- [ ] **Step 2: Run, expect FAIL**
- [ ] **Step 3: Implement**
- [ ] **Step 4: Run, expect PASS**
- [ ] **Step 5: Commit** `feat(macro): effective fed funds from the Fed Board H.15`

### Task 4: BLS, BEA and FOMC observations from the news release path

**Files:**
- Modify: `src/ingest/macro_series.py`, `src/news/macro.py` (the `run` function only)
- Test: `tests/test_macro_series.py`, `tests/test_news_macro.py` (the existing file. If it has a different name, use the file that tests `news.macro.run`.)

**Interfaces:**
- Consumes:
  - `news.macro._bls_values(payload) -> {series id: {"YYYY-MM": value}}`;
  - `news.macro._bea_values(payload, line) -> (dict, produced)`;
  - `RELEASES`;
  - FOMC released items' `meta["figures"]`. Check `parse_fomc_statement`'s figures keys and map them to lo/hi.
- Produces:
  - `BLS_IDS: dict[str, str]`, BLS series id → our id: `CUSR0000SA0→cpi`, `CUSR0000SA0L1E→cpi_core`, `CUUR0000SA0→cpi_nsa`, `CES0000000001→payrolls`, `LNS14000000→unrate`, `WPSFD4→ppi_fd`, `JTS000000000000000JOL→jolts_openings`.
  - `obs_from_bls(payload, released_at: datetime, vintage_known: bool) -> list[Obs]`.
  - `obs_from_bea(release: str, payload, released_at: datetime, vintage_known: bool) -> list[Obs]`, for release in `"gdp"|"pce"|"gdp_nominal"`:
    - gdp → line 1 → `gdp_real_saar`;
    - pce → line 1 → `pce_price`, line 25 → `pce_core_price`;
    - gdp_nominal (table T10105) → line 1 → `gdp_nominal`.
    - BEA periods are `2026Q3` (→ quarter start date) and `2026M09` (→ month start).
  - `obs_from_released_item(item, payload) -> list[Obs]`.
  - `news.macro.run` writes observations for each released item from the payload it already has. Thread the payload through `_resolve`, e.g. `_resolve` returns `(item, payload)` pairs internally, keeping its public return. It calls `macro_series.write_observations(ch, ...)`. An observation write failure is logged and never blocks the news write.
- Rules:
  - A released news item's observations carry `released_at = item.occurred_at` and `vintage_known=True`.
  - FOMC: a released statement writes `fomc_target_lo/hi` at period = meeting date, from now on only (no history).

- [ ] **Step 1: Failing tests**

```python
def test_bls_payload_to_observations_skips_dashes():
    payload = {"Results": {"series": [{"seriesID": "CUSR0000SA0", "data": [
        {"year": "2026", "period": "M09", "value": "331.2"},
        {"year": "2026", "period": "M08", "value": "-"}]}]}}
    obs = ms.obs_from_bls(payload, datetime(2026, 10, 15, 12, 30), True)
    assert [(o.series_id, o.period, o.value) for o in obs] == [("cpi", date(2026, 9, 1), 331.2)]

def test_bea_values_with_commas_and_quarters():
    payload = {"BEAAPI": {"Results": {"Data": [
        {"LineNumber": "1", "TimePeriod": "2026Q3", "DataValue": "31,456.7"}]}}}
    obs = ms.obs_from_bea("gdp_nominal", payload, datetime(2026, 10, 29, 12, 30), True)
    assert obs[0].series_id == "gdp_nominal" and obs[0].period == date(2026, 7, 1) and obs[0].value == 31456.7

def test_news_run_writes_observations_for_a_released_cpi(fake_ch):
    # Drive news.macro.run with a scheduled CPI item due and a fetch returning a BLS payload
    # that parses; assert macro_observations received cpi rows with released_at == the item's time,
    # and that a fetch whose observation write raises still writes the news item.
```

- [ ] **Step 2: Run, expect FAIL**
- [ ] **Step 3: Implement**
- [ ] **Step 4: Run** `tests/test_macro_series.py` and the news macro tests. Expect PASS, with no existing news test changed.
- [ ] **Step 5: Commit** `feat(macro): BLS, BEA and FOMC observations from the release the news job already fetches`

### Task 5: Census and jobless claims

**Files:**
- Modify: `src/ingest/macro_series.py`
- Create: `tests/fixtures/macro/census_marts.json`, `tests/fixtures/macro/census_resconst.json`, `tests/fixtures/macro/ar539.csv` (a few weeks, several states)
- Test: `tests/test_macro_series.py`

**Interfaces:**
- Produces:
  - `CENSUS_API = "https://api.census.gov/data/timeseries/eits/"`.
  - `parse_census(rows: list[list[str]], series_id: str) -> list[Obs]`. The JSON is an array whose first row is the header. Keep `seasonally_adj == "yes"`, and the total category with the level data type:
    - `marts`: `category_code == "44X72"`, `data_type_code == "SM"`;
    - `resconst`: `category_code == "TOTAL"`, `data_type_code == "STARTS"`.
    - **Verify both codes against the live API when saving fixtures.**
  - `fetch_census(series_id: str, since: date, fetch=httpx_get) -> list[Obs]`. Reads `CENSUS_API_KEY`; if it's unset, logs one warning and returns `[]`.
  - `DOL_AR539 = "https://oui.doleta.gov/unemploy/csv/ar539.csv"`.
  - `parse_ar539(text: str, since: date) -> list[Obs]`: national initial claims NSA = the sum over states of the initial-claims column per week-ending date, as `claims_initial`. **Verify the column (the ETA 539 state UI initial claims field) and whether a national SA series exists. If it does not, ship NSA as `SERIES["claims_initial"].seasonal == "NSA"`.**
- Census and DOL observations from these fetches use `released_at = estimated_release(...)` and `vintage_known=False`, unless the run is the scheduled daily poll that first sees a new period. Then `released_at` = the run time and `vintage_known=True`.

- [ ] **Step 1: Failing tests**

```python
def test_census_keeps_the_seasonally_adjusted_total():
    obs = ms.parse_census(json.loads(FIX("census_marts.json")), "retail_sales")
    assert obs and all(o.series_id == "retail_sales" for o in obs)
    assert len({o.period for o in obs}) == len(obs)  # one row per month

def test_census_without_key_returns_nothing(monkeypatch, caplog):
    monkeypatch.delenv("CENSUS_API_KEY", raising=False)
    assert ms.fetch_census("retail_sales", date(2026, 1, 1), fetch=lambda *a, **k: 1 / 0) == []

def test_ar539_sums_states_per_week():
    obs = ms.parse_ar539(FIX("ar539.csv"), date(2000, 1, 1))
    assert all(o.series_id == "claims_initial" for o in obs)
    assert obs[0].value == SUM_OF_FIXTURE_STATES_FOR_FIRST_WEEK
```

- [ ] **Step 2: Run, expect FAIL**
- [ ] **Step 3: Implement**
- [ ] **Step 4: Run, expect PASS**
- [ ] **Step 5: Commit** `feat(macro): Census retail sales and housing starts, Labor Department jobless claims`

### Task 6: Jobs, catch-up and backfill

**Files:**
- Modify: `src/ingest/macro_series.py`, `src/runtime.py` (runner functions plus registration beside `news:macro`), `src/scheduler.py` (schedules)
- Test: `tests/test_macro_series.py`, `tests/test_scheduler.py` (the existing schedule tests)

**Interfaces:**
- Produces:
  - `new_or_revised(stored_latest: dict[tuple[str, date], float], fetched: list[Obs]) -> list[Obs]`. Keeps an observation whose (series, period) is not stored, or whose value differs from the stored latest by more than 1e-9.
  - `stored_latest(ch, series_ids: list[str], since: date) -> dict[tuple[str, date], float]`.
  - `run_treasury(ch, today: date, fetch=httpx_get) -> int`: current month, nominal and real. On the 1st–3rd of a month it also reads the previous month.
  - `run_h15(ch, today, fetch) -> int`: the last 10 days.
  - `run_census(ch, today, fetch) -> int`.
  - `run_claims(ch, today, fetch) -> int`.
  - `run_catchup(ch, today, fetch) -> int`: BLS (one v2 request for all `BLS_IDS`, the last 2 years), BEA (gdp, pce, gdp_nominal; needs `BEA_API_KEY`), the last 3 months of periods. It writes `new_or_revised` rows with `released_at` = now and `vintage_known=False`.
  - `backfill(ch, start: date, fetch=httpx_get) -> int`: Treasury nominal from max(start, 1990), real from max(start, 2003), H.15 from start, BLS in 20-year chunks, BEA, Census, claims. Non-daily rows: `released_at = estimated_release`, `vintage_known=False`. Every function also calls `sync_catalog`.
  - CLI: `python -m src.ingest.macro_series backfill 2014-01-01`.
- Schedules, added to the `SCHEDULE` dict with a comment citing the spec:
  - `"ingest:treasury-curve": Schedule(hour=22, minute=30, weekdays=WEEKDAYS)`
  - `"ingest:h15": Schedule(hour=22, minute=40, weekdays=WEEKDAYS)`
  - `"ingest:census": Schedule(hour=14, minute=0)`
  - `"ingest:claims": Schedule(hour=13, minute=0, weekdays=frozenset({3}))`
  - `"ingest:macro-catchup": Schedule(hour=23, minute=0)`

- [ ] **Step 1: Failing tests**

```python
def test_new_or_revised_writes_only_changes():
    stored = {("cpi", date(2026, 9, 1)): 331.2}
    fetched = [ms.Obs("cpi", date(2026, 9, 1), 331.2, NOW, False),
               ms.Obs("cpi", date(2026, 8, 1), 330.0, NOW, False),
               ms.Obs("unrate", date(2026, 9, 1), 4.3, NOW, False)]
    assert [(o.series_id, o.period) for o in ms.new_or_revised(stored, fetched)] == \
        [("cpi", date(2026, 8, 1)), ("unrate", date(2026, 9, 1))]
    fetched[0] = ms.Obs("cpi", date(2026, 9, 1), 331.4, NOW, False)
    assert ("cpi", date(2026, 9, 1)) in {(o.series_id, o.period) for o in ms.new_or_revised(stored, fetched)}

def test_macro_jobs_are_scheduled_and_wired():
    for job in ("ingest:treasury-curve", "ingest:h15", "ingest:census", "ingest:claims", "ingest:macro-catchup"):
        assert job in scheduler.SCHEDULE
    # and runtime registers a runner for each (follow how the existing scheduler test checks wiring)
```

- [ ] **Step 2: Run, expect FAIL**
- [ ] **Step 3: Implement.** Runtime runner functions follow `_news_macro`'s shape: lazy import, then return the count.
- [ ] **Step 4: Run** the macro and scheduler tests. Expect PASS.
- [ ] **Step 5: Commit** `feat(macro): scheduled ingest, daily catch-up of missed releases, history backfill CLI`

### Task 7: Host guard for the macro module

**Files:**
- Modify: `tests/test_news_sources_guard.py`

**Interfaces:** none.

- [ ] **Step 1: Failing test** `test_macro_series_names_only_allowed_hosts`. It scans `src/ingest/macro_series.py` for host literals; each must be in `MACRO_ALLOWED = {"home.treasury.gov", "www.federalreserve.gov", "api.bls.gov", "apps.bea.gov", "api.census.gov", "oui.doleta.gov"}`. It also asserts the set of hosts found is non-empty. Watch it fail by temporarily adding a disallowed host literal to the module, then remove it.
- [ ] **Step 2: Run, expect PASS** on the real module. The repo-wide FRED test stays green.
- [ ] **Step 3: Commit** `test(macro): the macro module names only the agencies' own hosts`

### Task 8: findata API

**Files:**
- Create: `src/api/routes/macro.py`
- Modify: `src/api/main.py` (`include_router(macro_router, prefix="/v1", tags=["macro"])`), `src/api/models.py`, `src/api/queries.py`
- Test: `tests/test_api_macro.py` (fake ClickHouse, in the same style as `tests/test_api_earnings_reactions.py`)

**Interfaces:**
- Consumes: `macro_series.SERIES`, `pick_vintage`.
- Produces (the JSON shapes equifolio-api reads in Task 10):
  - **`GET /v1/macro`** → `{"as_of": str, "series": [{"id", "name", "unit", "frequency", "period", "value", "released_at", "change_prior", "change_year", "next_release": str|null}], "credits": [str]}`.
    - `change_prior` = value − the prior period's value. `change_year` = value − the value one year earlier (same period). Both are null when missing.
    - `next_release` comes from the macro calendar's scheduled news items for the matching release, where one exists (cpi/payrolls/ppi/jolts/gdp/pce).
  - **`GET /v1/macro/series/{id}?from=&to=&as_of=`** → `{"id", "unit", "points": [{"period", "value", "released_at", "vintage_known"}], "credits"}`. 404 for an unknown id. With `as_of`, the vintage rule applies.
  - **`GET /v1/macro/rates?as_of=`** → `{"as_of": str, "rf_3m": {"value": float, "date": str}|null, "rf_10y": …, "real_10y": …, "breakeven_10y": …, "effr": …, "credits": [str]}`.
    - Values are fractions.
    - "Latest value on or before `as_of`, null if more than 7 days older" applies to each leg.
    - `breakeven_10y` = `ust_par_10y − ust_real_10y`, only when both legs share a date (their latest common date ≤ as_of, within 7 days).
- Queries: `macro_points(series_ids, frm, to)` and `macro_latest_by_date(series_ids, as_of)`, both read `FINAL`.

- [ ] **Step 1: Failing tests**

```python
def test_rates_on_a_saturday_use_fridays_values_as_fractions(ch):
    body = get("/v1/macro/rates?as_of=2026-10-31")
    assert body["rf_10y"] == {"value": 0.0494, "date": "2026-10-30"}
    assert body["breakeven_10y"]["value"] == pytest.approx(0.0494 - REAL_10Y_FRIDAY / 100)

def test_rates_older_than_seven_days_are_null(ch):
    assert get("/v1/macro/rates?as_of=2026-11-09")["rf_10y"] is None

def test_breakeven_needs_both_legs_on_one_date(ch):
    # fixture where ust_real_10y is missing on the latest nominal date
    assert get_for(MISMATCH, "/v1/macro/rates?as_of=2026-10-31")["breakeven_10y"]["date"] == "2026-10-29"

def test_series_as_of_reads_the_first_vintage(ch):
    pts = get("/v1/macro/series/cpi?as_of=2026-11-01")["points"]
    assert pts[-1]["value"] == 3.0

def test_unknown_series_is_404(ch): ...
def test_macro_credits_include_the_bls_notice(ch):
    assert any("BLS.gov cannot vouch" in c for c in get("/v1/macro")["credits"])
```

- [ ] **Step 2: Run, expect FAIL**
- [ ] **Step 3: Implement.** Require a plan key like the other data routes (`Depends(require_plan)`). Every plan may read it, since it is public-domain data.
- [ ] **Step 4: Run** `tests/test_api_macro.py`, then the full suite. Expect all PASS.
- [ ] **Step 5: Commit** `feat(macro): /v1/macro, series history and the rates valuations read`

### Task 9: Backtest rates and the rate gate

**Files:**
- Modify: `scripts/fv_backtest.py`
- Test: `tests/test_fv_backtest.py` (the existing file. If absent, create it.)

**Interfaces:**
- Consumes: `macro_observations` (direct ClickHouse read at build).
- Produces:
  - `load_rates(ch) -> dict[str, list[tuple[date, float]]]` for `ust_par_10y` and `ust_real_10y`.
  - `rates_at(rates, d: date) -> dict`: `{"rf_10y": fraction|None, "breakeven_10y": fraction|None}`. Uses the same 7-day staleness and same-date rule as `/v1/macro/rates`.
  - `build` adds those two keys to every `inp` before writing it. This is harmless when the knobs are off: the Rust fields are `#[serde(default)]`.
  - `yearly_calibration(df) -> dict[int, float]`: the median of `dcf / price` per calendar year of `date`, over rows with `dcf > 0`.
  - `calibration_error(yearly: dict[int, float]) -> float`: mean of |m − 1|.
  - `track_record_rel(out_dir, years=3) -> dict[str, float]`: the `rel` per group, extracted from `track_record`, which now prints from it unchanged.
  - `rate_gate_report(base, cand, tr_base, tr_cand) -> dict` with keys:
    - `ic_base`, `ic_cand`, `ic_ok`: `ic_cand >= ic_base - 0.002`;
    - `yearly_base`, `yearly_cand`, `cal_err_base`, `cal_err_cand`, `cal_ok`: `cal_err_cand < cal_err_base`;
    - `track_base`, `track_cand`, `track_ok`: every group in `("undervalued", "fair", "expensive")` within 0.01 of the base, and `undervalued > fair > expensive` in the candidate;
    - `fit_median`: the median dcf/price over all rows; `fit_ok`: |fit_median − 1| ≤ 0.03;
    - `passes`: all four oks.
  - CLI: `python scripts/fv_backtest.py rate-gate BASE_DIR CAND_DIR` prints the report as JSON.
- Ruling to ledger: the spec's "overvalued" verdict is named `expensive` in this codebase.

- [ ] **Step 1: Failing tests** on synthetic frames:

```python
def test_calibration_error_is_mean_abs_distance_of_yearly_medians():
    df = frame(years={2019: [0.9, 1.1, 1.0], 2020: [1.4, 1.4]})
    y = BT.yearly_calibration(df)
    assert y == {2019: 1.0, 2020: 1.4} and BT.calibration_error(y) == pytest.approx(0.2)

def test_rate_gate_needs_all_four():
    rep = BT.rate_gate_report(base, cand_better_cal_same_ic, TR, TR)
    assert rep["passes"]
    assert not BT.rate_gate_report(base, cand_ic_drop_0_003, TR, TR)["passes"]
    assert not BT.rate_gate_report(base, cand_better_cal_same_ic, TR, {**TR, "fair": TR["fair"] - 0.02})["passes"]

def test_rates_at_uses_last_value_within_seven_days():
    rates = {"ust_par_10y": [(date(2026, 9, 30), 4.5)], "ust_real_10y": [(date(2026, 9, 30), 2.0)]}
    assert BT.rates_at(rates, date(2026, 10, 3)) == {"rf_10y": 0.045, "breakeven_10y": pytest.approx(0.025)}
    assert BT.rates_at(rates, date(2026, 10, 9)) == {"rf_10y": None, "breakeven_10y": None}
```

- [ ] **Step 2: Run, expect FAIL**
- [ ] **Step 3: Implement**
- [ ] **Step 4: Run, expect PASS**, then the full equifolio-data suite.
- [ ] **Step 5: Commit** `feat(backtest): point-in-time Treasury rates in the inputs and the rate-link gate`

## Part B — equifolio-api (worktree `../equifolio-api-macro`, branch `feat/macro-rates` from `main`)

### Task 10: findata rates client with a one-hour cache

**Files:**
- Modify: `src/services/findata.rs`
- Test: in-file `#[cfg(test)]`

**Interfaces:**
- Produces:
  - `#[derive(Debug, Clone, Deserialize)] pub struct RatePoint { pub value: f64, pub date: String }`.
  - `pub struct FindataRates { pub as_of: String, pub rf_3m: Option<RatePoint>, pub rf_10y: Option<RatePoint>, pub real_10y: Option<RatePoint>, pub breakeven_10y: Option<RatePoint>, pub effr: Option<RatePoint> }`, all `#[serde(default)]`.
  - `pub async fn fetch_macro_rates(client: &Client, config: &FindataConfig) -> Option<FindataRates>`.
  - `pub async fn macro_rates_cached(client: &Client, config: &FindataConfig) -> Option<FindataRates>`: a moka cache with a single key and 3600 s TTL, following `STATEMENTS`. A `None` (failure) is not cached.
  - `#[derive(Debug, Clone, Deserialize)] pub struct MacroPoint { pub period: String, pub value: f64 }`.
  - `pub async fn fetch_macro_series(client, config, id: &str, from: &str) -> Option<Vec<MacroPoint>>`.

- [ ] **Step 1: Failing test:** deserializing `{"as_of":"2026-10-31","rf_3m":{"value":0.0416,"date":"2026-10-30"},"rf_10y":null}` gives `rf_3m.value == 0.0416` and `rf_10y.is_none()`, and a body missing keys still parses.
- [ ] **Step 2: Run** `cargo test findata::tests::macro_rates`. Expect FAIL.
- [ ] **Step 3: Implement**
- [ ] **Step 4: Run, expect PASS**
- [ ] **Step 5: Commit** `feat(macro): findata rates client, cached an hour`

### Task 11: Black-Scholes on the live 3-month rate

**Files:**
- Modify: `src/services/black_scholes.rs`, `src/services/yahoo_options.rs`, the `Chain` type (in `src/services/cboe.rs` or wherever `Chain` is defined), and every caller of `fetch_chain`
- Test: in-file tests in `black_scholes.rs` and `yahoo_options.rs`

**Interfaces:**
- Consumes: `macro_rates_cached` (Task 10).
- Produces:
  - `Inputs` gains `pub rate: f64`.
  - `greeks` uses `i.rate`.
  - `RISK_FREE` stays as the fallback constant; its doc comment becomes "the fallback when the Treasury 3-month rate is unavailable".
  - `pub fn risk_free(rates: Option<&FindataRates>) -> (f64, &'static str)` returns `(rf_3m, "treasury_3m")`, else `(RISK_FREE, "fixed_4pct")`.
  - `parse_page` and `fetch_chain` take `rate: f64`.
  - `Chain` gains `risk_free_rate: f64` and `risk_free_source: String`, serialized. Regenerate and commit ts-rs bindings if `Chain` is exported.
  - Callers fetch `macro_rates_cached` once per request.

- [ ] **Step 1: Failing tests:**
  - `risk_free(None) == (0.04, "fixed_4pct")`;
  - `risk_free(Some(&rates_with_rf_3m(0.0416))) == (0.0416, "treasury_3m")`;
  - a call's delta at rate 0.0416 differs from the one at 0.04 and matches a hand-computed value to 1e-6.
- [ ] **Step 2: Run, expect FAIL**
- [ ] **Step 3: Implement**
- [ ] **Step 4: Run** `cargo test`. Expect all PASS.
- [ ] **Step 5: Commit** `feat(options): greeks discount at the Treasury 3-month rate, 4% only as the fallback`

### Task 12: Portfolio risk-free from the 3-month series

**Files:**
- Modify: `src/services/portfolio_analytics.rs`
- Test: in-file tests

**Interfaces:**
- Consumes: `fetch_macro_series(…, "ust_par_3m", from)` (Task 10).
- Produces:
  - `fn compounded_bill_return(points: &[MacroPoint], window: &[String]) -> Option<f64>`.
    - For each window date, take the latest point on or before it (percent → fraction) and compound `(1 + y)^(1/252) − 1` across the window.
    - `None` if fewer than 200 window dates are covered, mirroring the SGOV rule.
  - `build` uses it first and falls back to the SGOV computation when it is `None`.
  - `PortfolioAnalytics` gains `risk_free_source: String` (`"treasury_3m"` | `"sgov"` | `"none"`). Regenerate bindings if exported.

- [ ] **Step 1: Failing tests:**
  - a flat 4.00% over 252 dates compounds to 0.04 ± 1e-9;
  - 150 covered dates gives `None`;
  - a weekend gap uses Friday's value.
- [ ] **Step 2: Run, expect FAIL**
- [ ] **Step 3: Implement**
- [ ] **Step 4: Run** `cargo test`. Expect PASS.
- [ ] **Step 5: Commit** `feat(risk): the risk-free return is the Treasury bill's, SGOV only as the fallback`

### Task 13: Knob-gated rate-linked discount rate and terminal growth

**Files:**
- Modify: `src/services/fair_value.rs`, `src/services/ipo_valuation.rs`, `src/api/fair_value_inputs.rs`
- Test: in-file tests in `fair_value.rs`

**Interfaces:**
- Consumes: `macro_rates_cached` (Task 10). The backtest's `rf_10y`/`breakeven_10y` input keys (Task 9).
- Produces:
  - `FairValueInputs` gains `pub rf_10y: Option<f64>, pub breakeven_10y: Option<f64>` (`#[serde(default)]` is already on the struct).
  - `pub fn discount_rate(inputs: &FairValueInputs) -> f64`:
    - `if knob("RATE_LINKED", 0.0) > 0.0`, and `rf_10y` is `Some(r)`: `(r + knob("ERP", 0.035)).clamp(0.06, 0.11)`;
    - else `COST_OF_EQUITY`.
  - `pub fn terminal_growth(inputs: &FairValueInputs) -> f64`:
    - `if knob("TERMINAL_FROM_BREAKEVEN", 0.0) > 0.0`, and `breakeven_10y` is `Some(b)`: `b.clamp(0.015, 0.030)`;
    - else `TERMINAL_GROWTH`.
  - Every use of `TERMINAL_GROWTH` inside the DCF functions reads `terminal_growth(inputs)`. Thread a `tg: f64` parameter where the function has no `inputs`.
  - The three `discount_rate()` call sites (`fair_value.rs` ×2, `ipo_valuation.rs`) pass the inputs.
  - `fair_value_inputs.rs` fills `rf_10y` and `breakeven_10y` from `macro_rates_cached`. A failure leaves them `None`.
  - The doc comment on `discount_rate` keeps the 8% rationale and adds that the rate link is a backtest experiment, off in production (spec §6.2).

- [ ] **Step 1: Failing tests:**
  - `discount_rate(&base_inputs()) == 0.08` with or without `rf_10y` (no knob);
  - `terminal_growth(&base_inputs()) == 0.025`;
  - a pure helper `linked_rate(rf: f64, erp: f64) -> f64` (which `discount_rate` calls): `linked_rate(0.0494, 0.035) == 0.0844`, `linked_rate(0.005, 0.035) == 0.06`, `linked_rate(0.09, 0.035) == 0.11`;
  - `breakeven_growth(0.031) == 0.030`, `breakeven_growth(0.010) == 0.015`.

  Knobs are read once per process, so the knob branches are tested through these helpers, not through env vars.
- [ ] **Step 2: Run, expect FAIL**
- [ ] **Step 3: Implement**
- [ ] **Step 4: Run** `cargo test`. Expect all PASS. The existing `approx(discount_rate(), 0.08…)` test is updated to pass inputs.
- [ ] **Step 5: Commit** `feat(fair-value): rate-linked discount rate and breakeven terminal growth behind backtest knobs`

---

## After the plan (not executed here; needs the user's go-ahead, §7)

1. **Merge both branches.** Then, with one go-ahead, coordinated with equifolio-49, in this order (the backfill first: until a series has history, the jobs leave it alone rather than guess its release dates):
   - the DDL migration;
   - `python -m src.ingest.macro_series backfill 2014-01-01` against the shared ClickHouse;
   - the findata API and scheduler rebuild from a clean detached worktree;
   - the equifolio-api `:3001` deploy.
2. **Run the experiment:**
   - `build` once;
   - `run` three times: A with no knobs; B with `FV_X_RATE_LINKED=1` and `FV_X_ERP` fitted until `fit_ok`; C with B's knobs plus `FV_X_TERMINAL_FROM_BREAKEVEN=1`, refitting `FV_X_ERP`;
   - `score` each, then `rate-gate A B` and `rate-gate A C`;
   - write the report to `equifolio-api/docs/superpowers/2026-11-rate-linked-dcf-report.md`.
3. **The production switch** is the user's call on that report.

Not planned: the optional MCP `macro_rates` tool (spec §5.2 allows skipping it).
