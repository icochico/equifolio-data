# Market Fear & Greed (Phase 1 of the Market snapshot) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A market-wide Fear & Greed Index in equifolio-data — daily history from 2012, a nightly runner, and `GET /v1/market/fear-greed` that can also score today's session from live quotes.

**Architecture:** Four index series (`^GSPC`, `^VIX`, `SPY`, `IEF`) join the Yahoo EOD ingest. A ClickHouse query turns `eod_bars` and `options_sentiment` into six raw signals per session; a pure Python module scores each against its own trailing 756 sessions by reusing `src/api/fear_greed.py`, and `compute:market-fear-greed` writes the result to `market_fear_greed`. The endpoint reads that table and, when given live levels, recomputes signals 1, 4 and 6 for today.

**Tech Stack:** Python 3, ClickHouse (chdb in tests), polars, FastAPI, pytest.

**Spec:** `docs/superpowers/specs/2026-10-22-market-snapshot-design.md` (sections 2.2, 2.3, 5, 6, 8 phase 1).

## Global Constraints

- Labels: Extreme Fear below 25, Fear below 45, Neutral below 56, Greed below 76, Extreme Greed — reuse `fear_greed.BANDS`/`label_for`, do not copy them.
- Each signal is a percentile of its own trailing **756 sessions, at least 252**; history excludes the point being scored; the score is the equal-weighted average; `confidence` = 100 × signals present / 6.
- Everything here is **not redistributable** (Yahoo bars, Cboe delayed quotes): register `market_fear_greed` in `licensing.NON_REDISTRIBUTABLE`; customer keys get a 403 with `licensing.dataset_refusal`.
- No change to `fair_value*` code or the fair-value model. No `MODEL_VERSION` change.
- Migrations, backfills and container restarts on the shared stack are coordinated with e5 first. Docker images are built from a clean detached worktree, never the shared main tree. Never push.
- Call the platform "equifolio-data" in prose; code identifiers (`findata`) stay.

## Decisions this plan makes (not in the spec)

- **Signals 2 and 3 are computed from `eod_bars`, not `price_analytics`.** `price_analytics` only reaches back to 2024-03, and the spec's backfill starts in 2012.
- **The universe for signals 2, 3 and 5 is the 500 most-traded stocks by 20-session average dollar volume on each date**, excluding `fund_tickers` and `^` series. It is point-in-time without needing share-count history. If fewer than 400 qualify on a date, signals 2 and 3 are null for it.
- **Signal 5 uses ratio of sums** (Σ put OI / Σ call OI over the universe), not an average of per-stock ratios. Options capture started 2026-09-09, so this signal is missing (with its observation count) until about September 2027.
- **Live scoring lives in equifolio-data.** The endpoint takes optional `gspc`, `vix`, `spy`, `ief` query parameters; equifolio-api (Phase 2) passes its Yahoo quotes. The maths stays in one place.

## Review Focus

1. **A series missing for the latest session** (Yahoo publishes `^VIX` late, or a symbol 404s): that signal is null for the day, confidence drops to 83.3, the score is still produced — never a 0 that reads as Extreme Fear. Test in Task 2.
2. **Live parameters on a weekend or holiday:** the live row must replace the last session, not append a phantom session, and a zero, negative or non-finite live level is ignored. Tests in Task 2.
3. **The 2026-08-14 → 09-09 `eod_bars` hole and other thin days:** universe below 400 symbols nulls signals 2–3 instead of computing breadth from a few stocks. Test in Task 3.
4. **Index series whose last dates differ** (SPY has today, IEF does not): signal 6 uses only sessions where both exist, so it is null, not a return over mismatched days. Test in Task 3.
5. **Survivorship in breadth history:** `eod_bars` mostly holds today's listed symbols, so 2012-era breadth overstates survivors. Not fixable here; the endpoint's `notes` field states it. Test in Task 5.

---

### Task 1: Index series in the EOD ingest, and their full history

**Files:**
- Modify: `src/runtime.py` (`eod_universe`, around lines 275–297)
- Modify: `src/backfill.py` (add after `backfill_crypto`)
- Test: `tests/test_runtime.py`, `tests/test_eod.py`

**Interfaces:**
- Produces: `runtime.MARKET_SERIES: tuple[str, ...] = ("^GSPC", "^VIX", "SPY", "IEF")`; `backfill.backfill_market_series(ch_client, data_dir: str) -> int` (bar count loaded into `eod_bars`).

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_runtime.py
def test_eod_universe_always_prices_the_market_series(monkeypatch):
    monkeypatch.setattr("src.db.pg.all_symbols", lambda _c: [{"ticker": "AAPL"}])
    class _NoCH:
        def query(self, *_a, **_k): raise RuntimeError("down")
    out = runtime.eod_universe(object(), ch_client=_NoCH())
    assert set(runtime.MARKET_SERIES) <= set(out) and "AAPL" in out

# tests/test_eod.py — build a two-bar chart payload inline in the shape of the
# yahoo_eod.py docstring ({"chart":{"result":[{"timestamp":[...],"indicators":...}]}})
def test_yahoo_parse_keeps_a_caret_symbol():
    rows = eod._yahoo_parse(json.dumps(_chart_payload()), "^VIX")
    assert rows and {r["symbol"] for r in rows} == {"^VIX"}
```

- [ ] **Step 2: Run them to verify they fail**

Run: `pytest tests/test_runtime.py::test_eod_universe_always_prices_the_market_series tests/test_eod.py::test_yahoo_parse_keeps_a_caret_symbol -v`
Expected: FAIL (`MARKET_SERIES` not defined). If the parse test passes already, keep it as a guard.

- [ ] **Step 3: Implement**

Add `MARKET_SERIES` next to `eod_universe`, with a comment that these feed the market Fear & Greed; union them into the returned set in both the success and the fund-tickers-failed paths. Add `backfill_market_series` mirroring `backfill_crypto`: `EodScraper(list(MARKET_SERIES), provider="yahoo", full_history=True, data_dir=data_dir).run(as_of)` then `clickhouse.load(ch_client, "eod", as_of, data_dir=data_dir)`. The separate `data_dir` keeps the backfill's silver partition away from the nightly one.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest tests/test_runtime.py tests/test_eod.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/runtime.py src/backfill.py tests/test_runtime.py tests/test_eod.py
git commit -m "feat(eod): price ^GSPC, ^VIX, SPY and IEF for the market Fear & Greed"
```

### Task 2: Scoring module (pure)

**Files:**
- Modify: `src/api/fear_greed.py` (`score_component`, `compose`: add `min_history`)
- Create: `src/transform/market_fear_greed.py`
- Test: `tests/test_market_fear_greed.py`

**Interfaces:**
- Consumes: `fear_greed.Component`, `compose`, `label_for`.
- Produces:
  - `fear_greed.score_component(comp, value, history, min_history: int = MIN_HISTORY)` and `compose(series, components=COMPONENTS, min_history: int = MIN_HISTORY)` — default unchanged, so the per-stock index is unaffected.
  - `market_fear_greed.WINDOW = 756`, `MIN_HISTORY = 252`.
  - `SIGNALS: tuple[Component, ...]`, keys and directions exactly:
    `momentum_125d` (S&P 500 vs 125-day average, high=greed), `strength_52w` (52-week highs minus lows, high=greed), `breadth_200d` (share above 200-day average, high=greed), `vix_vs_50d` (VIX vs 50-day average, **high=fear**), `put_call_oi` (put/call open interest, **high=fear**), `safe_haven_20d` (stocks minus bonds, 20 days, high=greed). Family `"market"` for all.
  - `score_rows(rows: list[dict], start: str) -> list[dict]` — `rows` oldest-first with `dt` and the six keys (None allowed); returns one dict per row with `dt >= start`: `dt, score, label, confidence`, and for each key `<key>` (raw) and `<key>_score`, each scored against the 756 rows before it.
  - `live_signals(bars: dict[str, list[float]], quotes: dict[str, float]) -> dict[str, float | None]` — `bars` maps `"^GSPC"|"^VIX"|"SPY"|"IEF"` to the last closes oldest-first (excluding today); returns `momentum_125d`, `vix_vs_50d`, `safe_haven_20d` with the live level standing in as the latest close.
  - `apply_live(rows: list[dict], live: dict, today: str) -> list[dict]` — replaces the last row's three live keys if its `dt == today`, else appends `{dt: today, **live, strength_52w/breadth_200d/put_call_oi: last row's values}`.

Raw definitions (the SQL in Task 3 uses the same ones):
- `momentum_125d = close / avg(last 125 closes incl. today) − 1`
- `vix_vs_50d = close / avg(last 50 closes incl. today) − 1`
- `safe_haven_20d = (SPY adj close / its close 20 sessions back − 1) − (same for IEF)`

- [ ] **Step 1: Write the failing tests**

```python
from src.transform import market_fear_greed as M

def _rows(n, **over):
    return [{"dt": f"d{i:04d}", "momentum_125d": i / n, "strength_52w": 0.1, "breadth_200d": 0.5,
             "vix_vs_50d": -i / n, "put_call_oi": None, "safe_haven_20d": 0.0, **over} for i in range(n)]

def test_a_steady_rally_reads_greed_and_names_the_missing_options_signal():
    out = M.score_rows(_rows(800), start="d0799")
    assert len(out) == 1 and out[0]["score"] >= 56 and out[0]["label"] in ("Greed", "Extreme Greed")
    assert out[0]["confidence"] == 83.3 and out[0]["put_call_oi_score"] is None

def test_fewer_than_252_sessions_of_history_scores_nothing():
    assert M.score_rows(_rows(200), start="d0199")[0]["score"] is None

def test_only_the_trailing_756_sessions_count():
    rows = _rows(1000)
    for r in rows[:244]:
        r["momentum_125d"] = 99.0   # far outside the window; must not drag the percentile
    assert M.score_rows(rows, start="d0999")[0]["momentum_125d_score"] == 100.0

def test_a_missing_vix_print_drops_the_signal_not_the_score():
    rows = _rows(800); rows[-1]["vix_vs_50d"] = None
    out = M.score_rows(rows, start="d0799")[0]
    assert out["score"] is not None and out["vix_vs_50d_score"] is None and out["confidence"] == 66.7

def test_live_levels_stand_in_for_todays_close():
    bars = {"^GSPC": [100.0] * 124, "^VIX": [20.0] * 49, "SPY": [100.0] * 20, "IEF": [100.0] * 20}
    live = M.live_signals(bars, {"^GSPC": 125.0, "^VIX": 10.0, "SPY": 110.0, "IEF": 100.0})
    assert live["momentum_125d"] == pytest.approx(125 / ((124 * 100 + 125) / 125) - 1)
    assert live["vix_vs_50d"] < 0 and live["safe_haven_20d"] == pytest.approx(0.10)

@pytest.mark.parametrize("bad", [0.0, -5.0, float("nan"), float("inf")])
def test_a_nonsense_live_level_is_ignored(bad):
    bars = {"^GSPC": [100.0] * 124, "^VIX": [20.0] * 49, "SPY": [100.0] * 20, "IEF": [100.0] * 20}
    assert M.live_signals(bars, {"^GSPC": bad})["momentum_125d"] is None

def test_live_on_a_session_day_replaces_and_on_a_holiday_does_not_append_twice():
    rows = _rows(3)
    assert len(M.apply_live(rows, {"momentum_125d": 9.0}, today="d0002")) == 3
    appended = M.apply_live(rows, {"momentum_125d": 9.0}, today="d0003")
    assert len(appended) == 4 and appended[-1]["breadth_200d"] == rows[-1]["breadth_200d"]
```

(`live_signals` with fewer bars than a window needs returns None for that signal; add `import pytest`.)

- [ ] **Step 2: Run to verify failure**

Run: `pytest tests/test_market_fear_greed.py -v`
Expected: FAIL (module not found)

- [ ] **Step 3: Implement**

Thread `min_history` through `score_component`/`compose` in `fear_greed.py`. In `score_rows`, for each output row call `fg.compose(rows[max(0, i - WINDOW):i + 1], SIGNALS, min_history=MIN_HISTORY)` and spread its `components` into `<key>`/`<key>_score`. `apply_live` returns a new list (no mutation of the input). Module docstring: what the index is, the four decisions at the top of this plan, and that nothing here is redistributable.

- [ ] **Step 4: Run tests**

Run: `pytest tests/test_market_fear_greed.py tests/test_fear_greed.py -q`
Expected: PASS (per-stock tests unchanged)

- [ ] **Step 5: Commit**

```bash
git add src/api/fear_greed.py src/transform/market_fear_greed.py tests/test_market_fear_greed.py
git commit -m "feat(market-fear-greed): score six market signals against their own three years"
```

### Task 3: Signals from ClickHouse, the table and `build`

**Files:**
- Create: `src/db/clickhouse/ddl/044_market_fear_greed.sql` (044 is free on every local branch as of 2026-10-22; re-check `git ls-tree` on main before committing)
- Modify: `src/transform/market_fear_greed.py`
- Test: `tests/test_market_fear_greed_chdb.py` (pattern: `tests/test_market_snapshot_chdb.py`)

**Interfaces:**
- Produces:
  - Table `market_fear_greed`: `dt Date`, `score Nullable(Float64)`, `label LowCardinality(String)`, `confidence Float64`, for each of the six keys `<key> Nullable(Float64)` and `<key>_score Nullable(Float64)`, `universe_n UInt32`, `computed_at DateTime DEFAULT now()`; `ReplacingMergeTree(computed_at) ORDER BY dt`. Header comment: inputs, licence, the 756/252 rule.
  - `UNIVERSE_N = 500`, `UNIVERSE_MIN = 400`.
  - `signals_sql(start: str, end: str) -> str` — one row per `^GSPC` session in `[start, end]`: `dt`, the six raw keys, `universe_n`.
  - `build(ch, as_of: date, start: date | None = None) -> int` — reads signals from `start − 1,200 calendar days` (so the first scored row has 756 sessions behind it) to `as_of`; `start` defaults to `as_of − 14 days` (heals a short gap like the EOD ingest's window); inserts `score_rows(...)` for `dt >= start`; returns rows written.
  - `read_rows(ch, days: int) -> list[dict]` and `read_bars(ch) -> dict[str, list[float]]` (last 125 closes per index series) for Task 5.

SQL shape (decided here; the implementer writes the exact query):
- Index signals: windowed `avg(close) OVER (PARTITION BY symbol ORDER BY dt ROWS BETWEEN 124 PRECEDING AND CURRENT ROW)` on `eod_bars FINAL` for `^GSPC`, 49 for `^VIX`; `lagInFrame(adj_close, 20)` for SPY and IEF, joined on `dt` so a session missing from either leaves `safe_haven_20d` null.
- Universe per date: rank symbols by 20-session average of `close × volume`, keep the top 500, excluding `symbol IN (SELECT ticker FROM fund_tickers)` and `startsWith(symbol, '^')`. A symbol needs 252 prior sessions to count for strength and 200 for breadth. Strength = (#`adj_close >= 0.95 × max252`) − (#`adj_close <= 1.05 × min252`), over `universe_n`. If `universe_n < 400`, strength and breadth are null.
- Put/call: `sum(put_open_interest) / nullIf(sum(call_open_interest), 0)` from `options_sentiment FINAL` for that date's universe.

- [ ] **Step 1: Write the failing chdb tests**

Fixture: `eod_bars`, `fund_tickers`, `options_sentiment` and the new DDL in a chdb session; synthetic bars for `^GSPC`, `^VIX`, `SPY`, `IEF` and 450 stocks over 300 sessions; one ETF `VOO` in `fund_tickers` with the highest dollar volume.

```python
def test_signals_for_a_uniform_rally(db):
    row = _signals(db)[-1]
    assert row["breadth_200d"] == 1.0 and row["strength_52w"] == 1.0
    assert row["momentum_125d"] > 0 and row["universe_n"] == 450      # VOO excluded

def test_a_thin_universe_day_nulls_strength_and_breadth(db_thin):        # 350 stocks on the last day
    row = _signals(db_thin)[-1]
    assert row["breadth_200d"] is None and row["strength_52w"] is None and row["momentum_125d"] is not None

def test_ief_missing_today_nulls_safe_havens_only(db_no_ief_today):
    row = _signals(db_no_ief_today)[-1]
    assert row["safe_haven_20d"] is None and row["vix_vs_50d"] is not None

def test_put_call_is_a_ratio_of_sums(db):
    # fixture: two universe names with put/call OI 100/100 and 900/300
    # -> 1000/400 = 2.5 (a mean of per-stock ratios would give 2.0)
    assert _signals(db)[-1]["put_call_oi"] == pytest.approx(2.5)

def test_build_writes_once_per_session_and_rebuilding_replaces(db):
    assert M.build(db, AS_OF, start=AS_OF - timedelta(days=6)) == 5
    M.build(db, AS_OF, start=AS_OF - timedelta(days=6))
    assert db.query("SELECT count() FROM market_fear_greed FINAL").result_rows[0][0] == 5
```

- [ ] **Step 2: Run to verify failure**

Run: `pytest tests/test_market_fear_greed_chdb.py -v`
Expected: FAIL (`signals_sql` not defined)

- [ ] **Step 3: Implement the DDL, `signals_sql`, `build`, `read_rows`, `read_bars`**

- [ ] **Step 4: Run tests**

Run: `pytest tests/test_market_fear_greed_chdb.py tests/test_market_fear_greed.py tests/test_migrate_ch.py -q`
Expected: PASS (the migrate test checks numbering stays unique)

- [ ] **Step 5: Commit**

```bash
git add src/db/clickhouse/ddl/044_market_fear_greed.sql src/transform/market_fear_greed.py tests/test_market_fear_greed_chdb.py
git commit -m "feat(market-fear-greed): signals from eod_bars and options, table and build"
```

### Task 4: Runner and schedule

**Files:**
- Modify: `src/runtime.py` (`default_runners`, ClickHouse block; new `_compute_market_fear_greed`)
- Modify: `src/scheduler.py` (`JOBS`)
- Modify: `src/api/health.py` (max-age table)
- Test: `tests/test_runtime.py`, `tests/test_scheduler.py`

**Interfaces:**
- Produces: job `compute:market-fear-greed`, `Schedule(hour=8, minute=15, weekdays=frozenset({1, 2, 3, 4, 5}))` (Tue–Sat 08:15 UTC: after `load:all` 07:00 has brought in the previous evening's bars and the 05:00 settle run). Health max age `36 * 60` minutes, as `ingest:eod`. `_compute_market_fear_greed(ch_client) -> int` raises `RuntimeError` when `build` writes 0 rows.

- [ ] **Step 1: Failing tests**

```python
def test_market_fear_greed_is_wired_with_clickhouse():
    assert "compute:market-fear-greed" in runtime.default_runners(ch_client=object())
    assert "compute:market-fear-greed" in JOBS

def test_market_fear_greed_runs_after_the_load():
    j = JOBS["compute:market-fear-greed"]
    assert (j.hour, j.minute) > (JOBS["load:all"].hour, JOBS["load:all"].minute)

def test_a_run_that_writes_nothing_fails(monkeypatch):
    monkeypatch.setattr("src.transform.market_fear_greed.build", lambda *_a, **_k: 0)
    with pytest.raises(RuntimeError):
        runtime._compute_market_fear_greed(object())
```

- [ ] **Step 2: Run to verify failure** — `pytest tests/test_runtime.py tests/test_scheduler.py -q` → FAIL
- [ ] **Step 3: Implement** — with a `JOBS` comment saying why 08:15 Tue–Sat.
- [ ] **Step 4: Run** — `pytest tests/test_runtime.py tests/test_scheduler.py tests/test_health_alerts.py -q` → PASS
- [ ] **Step 5: Commit** — `git commit -m "feat(market-fear-greed): nightly compute:market-fear-greed"`

### Task 5: `GET /v1/market/fear-greed`

**Files:**
- Modify: `src/api/routes/data.py` (new route after `fear_greed`)
- Modify: `src/api/models.py` (after `FearGreedResponse`)
- Modify: `src/api/licensing.py` (`NON_REDISTRIBUTABLE`)
- Modify: `docs/api.md` (the endpoint, its parameters and licence)
- Test: `tests/test_market_fear_greed_route.py` (pattern: `tests/test_market_snapshot_route.py`, with a `_FakeCH` and `app.dependency_overrides[deps.get_client]`)

**Interfaces:**
- Consumes: `market_fear_greed.read_rows`, `read_bars`, `live_signals`, `apply_live`, `score_rows`, `SIGNALS`.
- Produces (Phase 2 relies on this exact shape):
  - `GET /v1/market/fear-greed?days=400&gspc=&vix=&spy=&ief=` (`days` ≤ 4000; live params optional floats).
  - `MarketFearGreedResponse`: `dt: str`, `score: float | None`, `label: str`, `confidence: float`, `components: list[FearGreedComponent]` (reuse the model; `raw`, `score`, `observations`), `missing: list[str]`, `history: list[FearGreedPoint]`, `live: bool`, `notes: list[str]`, `redistributable: bool = False`.
  - `licensing.NON_REDISTRIBUTABLE["market_fear_greed"]` with licence "Vendor EOD terms (Yahoo Finance ToS); Cboe delayed-quote terms" and attribution "Derived from delayed vendor EOD data and Cboe delayed quotes".

Behaviour:
- Without live params: latest stored row, history from the table, wrapped in `_cached(["market-fear-greed", days], ...)`.
- With any live param: not cached; `rows = apply_live(read_rows(ch, 1200), live_signals(read_bars(ch), quotes), today=<America/New_York date>)`, then today's row is `score_rows(rows, start=today)[0]`; `live: true`. History stays the stored history.
- `notes` always includes the survivorship sentence ("Breadth and strength before 2024 use today's listed stocks, so they overstate survivors.") and, while `put_call_oi` is missing, "Options positioning joins once a year of capture exists (from about September 2027)."
- Customer key: 403 with `licensing.dataset_refusal("market_fear_greed")`. Empty table: 200 with `score: null`, `label: "Unavailable"`.

- [ ] **Step 1: Failing tests**

```python
def test_internal_key_gets_the_latest_reading_and_history(): ...
    # score, label, confidence 83.3, 5 components, missing names "Put/call open interest", history ascending, live False
def test_customer_key_is_refused_with_the_terms():          # free plan -> 403, body names Yahoo
def test_live_quotes_rescore_today(): ...                     # gspc far above its average -> momentum component score 100, live True
def test_a_zero_live_level_falls_back_to_the_stored_signal():
def test_empty_table_reads_unavailable_not_neutral():         # score None, label "Unavailable"
def test_notes_state_the_survivorship_limit():
```

Write each with concrete fake rows and exact assertions as in `tests/test_market_snapshot_route.py`.

- [ ] **Step 2: Run to verify failure** — `pytest tests/test_market_fear_greed_route.py -v` → FAIL (404)
- [ ] **Step 3: Implement the model, licence entry, route, and the `docs/api.md` section**
- [ ] **Step 4: Run** — `pytest tests/test_market_fear_greed_route.py tests/test_api_licensing_routes.py -q` → PASS; then the whole suite `pytest -q` and compare failures with main (the 5 known billing/keys/sdk environment failures are expected).
- [ ] **Step 5: Commit** — `git commit -m "feat(api): /v1/market/fear-greed with optional live rescoring"`

### Task 6: Backfill and go-live (shared stack — ask e5 first)

**Files:** none changed; results recorded in the PR/merge message.

- [ ] **Step 1:** Message e5: migration 044, a Yahoo backfill of four symbols, a ~1-minute `build` from 2012, then an api + scheduler restart. Wait for the quiet signal.
- [ ] **Step 2:** Merge to main locally (no push), build images from a clean detached worktree of main, run the migrate service, then `docker compose up -d --no-build --no-deps api` and restart the scheduler.
- [ ] **Step 3:** In the api container: `python -c "from src.backfill import backfill_market_series; from src.cli import _ch_client; print(backfill_market_series(_ch_client(), '/tmp/mfg'))"`
  Expected: several thousand bars; then `SELECT symbol, min(dt), max(dt) FROM eod_bars FINAL WHERE symbol IN ('^GSPC','^VIX') GROUP BY symbol` shows both from before 2009 to the last session.
- [ ] **Step 4:** `python -c "from datetime import date; from src.transform.market_fear_greed import build; from src.cli import _ch_client; print(build(_ch_client(), date.today(), start=date(2012, 1, 3)))"`
  Expected: about 3,700 rows.
- [ ] **Step 5: Sanity checks** (they test the model, not the code): 2020-03-16 reads Extreme Fear; 2021-11-08 reads Greed or Extreme Greed; 2022-06-16 reads Fear or Extreme Fear; the latest row has confidence 83.3. If a date reads the wrong way, stop and report before Phase 2.
- [ ] **Step 6:** Do not read or handle an API key. Check the table instead (`SELECT dt, score, label, confidence FROM market_fear_greed FINAL ORDER BY dt DESC LIMIT 3`), and ask the user to open `/v1/market/fear-greed` with their internal key; expect 200 and the same latest reading.
