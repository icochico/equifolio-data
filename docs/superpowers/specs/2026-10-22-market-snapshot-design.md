# Market snapshot: design

Date: 2026-10-22. Status: draft for review.

A "Market snapshot" card on the dashboard home page, directly above the
Portfolio map. It has:

- an AI-written headline, summary and five bullets about the day's market;
- a market-wide **Fear & Greed Index**;
- the **Equifolio Valuation Index**, which says how stretched US stock
  valuations are;
- tiles for the VIX, the S&P 500 and Bitcoin.

It spans all three repos: equifolio-data computes the two indexes,
equifolio-api writes and stores the AI snapshot and composes the response,
and equifolio-dashboard draws the card.

## 1. What was agreed

| Decision | Choice |
|---|---|
| What the AI writes from | **Web search** (Gemini with Google Search grounding). This is the one place the app lets a model use material we did not hand it, so every bullet carries the sources the search returned, and they are shown on the card. |
| How often | Every 30 minutes during US market hours (09:30–16:00 ET), once after the close (16:15 ET), and once at 09:00 ET on weekends and market holidays. About 15 runs a trading day. |
| Valuation Index method | A composite of four absolute measures, each scored as a percentile of its own history. The cap-weighted fair-value gap is one of the four, using only the parts of our fair value that are not relative to peers (see 2.1). |
| Fear & Greed method | Six market-wide signals, each scored as a percentile of its own trailing history, averaged on 0–100. Same scale and labels as the per-stock index. |
| Placement | Above the Portfolio map in `PortfolioBriefing.tsx`, laid out like the reference screenshot. |

## 2. The two indexes (equifolio-data)

### 2.1 Equifolio Valuation Index

**Why not just average our fair values.** Much of a stock's fair value
comes from its peers' multiples. If the whole market re-rates by 20%, each
stock's peers re-rate with it, its fair value rises too, and the
price-to-fair-value gap barely moves. An index built that way would read
"fair" at the top of a bubble. A market-level measure must be anchored to
something outside the market: earnings, cash, sales, interest rates, the
economy.

**Universe.** The 500 largest US-listed common stocks by market value on
each date, chosen point-in-time (no survivorship). Funds and ADRs are
excluded. Financials (SIC 6000–6799) are excluded from the sales and
free-cash-flow measures, because neither means anything for a bank. They
stay in the earnings measure.

**Aggregates, not medians.** Each measure is the sum of market values over
the sum of the trailing-year figure, so a loss-making company counts with
its loss. This is how index-level P/E is defined, and it matches the
cap-weighting asked for.

The four measures:

| # | Measure | Built from | Direction |
|---|---|---|---|
| 1 | **Equity risk premium**: aggregate earnings yield minus the 10-year real Treasury yield | Filed trailing net income; the Federal Reserve Board H.15 10-year TIPS yield (`DFII10`), downloaded from the Board, not FRED | Lower premium = more stretched |
| 2 | **Aggregate price / free cash flow** and **price / sales**, averaged as one measure | Filed operating cash flow minus capex; filed revenue | Higher = more stretched |
| 3 | **Cap-weighted price / fair value**, using only the DCF and own-history arms of our fair value | `fv-batch` point-in-time outputs (`dcf`, `own_multiples`), blended at the weights the model gives those two arms | Higher = more stretched |
| 4 | **Market value / GDP** | Total market value of the universe; BEA nominal GDP (quarterly, from the BEA API, not FRED), using the latest release available on each date | Higher = more stretched |

- **Point-in-time.** Every filed figure obeys `filed <= dt`, exactly like
  the existing `fundamentals_snapshot`. GDP uses its first release date,
  not the quarter's end.
- **Scoring.** Each measure becomes a percentile of its own history since
  2010-01-01. SEC financials in machine-readable form start in 2009, and a
  trailing year needs four quarters. The four percentiles are averaged
  into a 0–100 score. If a measure is missing on a date, the score is
  averaged over the rest, and `confidence` is the share present.
- **Labels.** 0–20 Bargain, 20–40 Cheap, 40–60 Fair, 60–80 Stretched,
  80–100 Extreme. The two ends of the bar read "Bargain" and "Extreme",
  as in the screenshot.
- **Honesty about history.** About 15 years is one full cycle, not
  several. The explanation says so, and the score is labelled as relative
  to 2010 onwards.

**Backtest gate (before the bar is shown).** Add
`scripts/valuation_index_backtest.py`. It computes the index monthly from
2010, then checks it against the S&P 500's (SPY's) total return over the
next 12, 24 and 36 months. It reports:

- the rank correlation;
- the return in each fifth of the index;
- the same checks for each measure on its own.

The gate passes if the composite's 24-month rank correlation is negative,
with a bootstrap 90% interval that excludes zero, using block bootstrap
for overlapping windows. If the composite fails, the card shows the index
without the "Stretched"-type verdict wording, and we revisit the measures.
Results are written to `docs/ratings/valuation-index-fit.md`, as the
ratings fits are.

**Fair-value history for measure 3.** No history of fair values is stored
today; `fair_values` is overwritten daily. The backtest pipeline
(`fv_backtest.py` → `fv-batch`) already rebuilds point-in-time fair values.
A month-end run from 2010 over the universe gives the history. Going
forward, the daily compute stores today's value.

**Storage.** A new table `market_valuation_index` has one row per date:

- `dt`, `score`, `label`, `confidence`;
- each measure's raw value and percentile;
- `universe_n`, `computed_at`.

It is written by a new runner, `compute:valuation-index`, which runs daily
after `compute:market-snapshot`. A one-off backfill covers 2010 to today
at month-ends, and daily from 2025-01-01.

### 2.2 Market Fear & Greed Index

| # | Signal | Built from | Greed when |
|---|---|---|---|
| 1 | Momentum | S&P 500 vs its 125-day average | Above |
| 2 | Strength | Universe stocks within 5% of their 52-week high minus those within 5% of their low, as a share | High |
| 3 | Breadth | Share of universe stocks above their 200-day average | High |
| 4 | Volatility | VIX vs its 50-day average | Below (inverted) |
| 5 | Options | Put/call open-interest ratio summed across the universe (`options_sentiment`) | Low (inverted) |
| 6 | Safe havens | 20-day return of SPY minus that of IEF (7–10-year Treasuries) | High |

- **Universe signals.** Signals 2 and 3 come from `price_analytics`, which
  already holds 52-week high/low distance and price vs the 200-day average
  per stock.
- **New price series.** Signals 1, 4 and 6 need `^GSPC`, `^VIX`, `SPY` and
  `IEF` daily bars. These are added to the existing EOD ingest (Yahoo,
  internal use only, the same terms as `eod_bars`).
- **Scoring.** Each signal is a percentile of its own trailing three years
  (756 sessions, at least 252), the method of the per-stock
  `fear_greed.py`. The equal-weighted average gives 0–100, and
  `confidence` is the share of signals present.
- **Labels.** The same as the per-stock index: Extreme Fear below 25, Fear
  below 45, Neutral below 56, Greed below 76, Extreme Greed.
- **Storage and runner.** A new table `market_fear_greed` (`dt`, `score`,
  `label`, `confidence`, each signal's raw value and percentile), written
  by a runner `compute:market-fear-greed`. It runs daily after the EOD
  load. During the session the API recomputes signals 1, 4 and 6 from live
  quotes against the stored history, so the bar moves intraday. Signals 2,
  3 and 5 stay at the last close.
- **Backfill.** From 2012 for the price signals. The options signal starts
  when options capture started. Before that, the score averages five
  signals at lower confidence.

### 2.3 Endpoints

- `GET /v1/market/valuation-index?days=` returns the latest row, with each
  measure's value and percentile and an explanation string per measure,
  plus `history` (dt, score) for the requested window. The default is
  3,650 days at month-ends.
- `GET /v1/market/fear-greed?days=` has the same shape, with daily
  history.

Both are cached like the other `/v1` reads and carry `use_restriction` (see
section 5).

## 3. The AI snapshot (equifolio-api)

### 3.1 Generation

`services/market_snapshot.rs` holds a new scraper job, `market_snapshot`.
It is registered in `KNOWN_JOBS`, `register_if_enabled!` and
`builtin_defaults()`. Its schedule follows section 1. Times are Eastern;
the job converts, and it skips NYSE holidays from a small built-in holiday
table, the same list the data platform's calendar uses if one is present.

**Inputs handed to the model:**
- the date and time in ET, and whether the market is open;
- S&P 500, Nasdaq, Dow and Russell 2000 levels and day changes;
- the VIX, Bitcoin, and the 10-year yield when available;
- the five biggest gainers and losers among the 500 largest companies,
  each with its latest 8-K headline from `/events`.

**The call.** Gemini (`gemini-3.5-flash`, then `-flash-lite`) with the
Google Search tool. It's added to `services/llm.rs` as
`generate_grounded()`. **Only models with search are allowed**: Groq and
any ungrounded model are never used for this job.

**The model returns JSON:**
- `headline`: 70 characters at most;
- `summary`: two sentences, 280 characters at most;
- `bullets`: exactly five, each with `text` (60 characters at most) and a
  `tone` of positive, negative or neutral (the coloured dots).

**Sources** come from the response's grounding metadata (the supports that
map text segments to search results), never from URLs the model writes.
Each bullet keeps the sources whose supports overlap it. The card shows
the source domains, linked. It also meets Gemini's grounding display
requirements (the search entry point), which must be checked against the
current Gemini API terms at implementation.

### 3.2 Validation (before a snapshot is stored)

A snapshot is rejected, and the last good one kept, if any of these fail:

1. **Shape.** The JSON parses; one headline, one summary and five bullets,
   each within its length limit.
2. **Our figures agree.** Any level or percentage quoted for an instrument
   we supplied (the four indexes, the VIX, Bitcoin) matches our figure
   within rounding: ±0.05 percentage points, and the level to the digits
   quoted.
3. **Sources.** At least three distinct sources across the snapshot, and
   every bullet has at least one. A bullet that states a figure we did not
   supply (oil at $97) must have a source on that bullet.
4. **Freshness.** At least one source is dated today or yesterday, when
   the metadata carries a date.

Each rejection is logged with its reason. Three rejections in a row log a
warning.

### 3.3 Storage and endpoint

The new migration `NNN_market_snapshots.sql` creates `market_snapshots`:

- `id`, `generated_at`, `model`;
- `status` (`ok` | `rejected`), `reject_reason`;
- `payload` (JSON: headline, summary, bullets with tone and sources);
- `inputs` (JSON: the figures we handed it).

Rejected rows are kept for auditing. Rows older than 90 days are pruned.

`GET /api/market/snapshot` is in the authed group and returns
`ApiResponse<MarketSnapshot>`:

- `market_status` (`open` | `closed` | `pre` | `after`), `as_of`;
- `ai`, or null when there is none: headline, summary, bullets,
  `generated_at`, `stale`;
- `fear_greed` and `valuation_index`, or null when unavailable: score,
  label, confidence, and the parts for the explanation;
- `quotes`: `vix`, `sp500`, `bitcoin`, each a level, a day change in
  percent, and a source.

**Quotes.** The S&P 500 comes from the existing `/api/market/indices`
Yahoo path. `^VIX` and `BTC-USD` are added to the same Yahoo quote call,
internal use only.

**Freshness rule.** During the session, an AI text older than 90 minutes
has `stale: true` and the card shows its real age. Older than 6 hours, the
text is dropped (`ai: null`) and the card says the summary is unavailable.
The indexes and tiles are unaffected.

**Cache.** The response is cached for 60 seconds on `AppState`. The AI
text only changes every 30 minutes.

## 4. The card (equifolio-dashboard)

`app/components/portfolio/overview/MarketSnapshot.tsx`, with the hook
`app/hooks/useMarketSnapshot.ts` refetching every 5 minutes while the page
is visible. It's rendered in `PortfolioBriefing.tsx` directly above the
"Portfolio map" card, using the page's existing `Card` styling and tokens
(`bg-surface`, `border-edge`, `text-up`, `text-down`, `text-caution`).

From top to bottom:

1. "MARKET SNAPSHOT", with the status dot (green when open), "Market Open"
   or "Market Closed", and "Updated N minutes ago".
2. The headline, then the summary.
3. **Fear & Greed**: the score and label at the right, a segmented bar
   (dots, as in the screenshot) filled to the score, ends labelled Fear and
   Greed. The label opens a glossary entry listing the six signals with
   today's reading of each.
4. **Equifolio Valuation Index**: the label at the right (Stretched,
   coloured by band), the same bar, ends Bargain and Extreme. The glossary
   entry lists the four measures and says history starts in 2010.
5. **Tiles**: VIX, S&P 500 and Bitcoin, each with a level and a coloured
   day change. A missing value shows "—", never 0.
6. "MARKET SUMMARY": five bullets with tone dots, then a line of source
   links.

**States:**
- With no AI text, sections 2 and 6 are replaced by one muted line.
- An index below half confidence shows "—" on its bar.
- Loading shows a skeleton of the same height, so the page doesn't jump.
- The card works at 390px with a 16px gutter, and the tiles wrap to two
  rows below 360px.

**New glossary entries** in `app/lib/glossary.ts`: `market_fear_greed`
and `valuation_index`, which opens by hand only.

## 5. Licensing and editions

| Piece | Source | May be redistributed |
|---|---|---|
| AI text and its sources | Gemini with Google Search | No: internal edition only |
| VIX, S&P 500, Bitcoin tiles | Yahoo quotes | No |
| Fear & Greed | Yahoo bars, `price_analytics`, `options_sentiment` | No |
| Valuation Index, today | Filings + Fed Board H.15 + BEA + resellable IEX closes | Yes |
| Valuation Index, history | Needs prices from 2010; before October 2025 we hold only Yahoo `eod_bars` | Yes, once a redistributable price history is in place (7.1) |

**Editions:**
- **Internal edition:** the full card.
- **Resellable edition:** the Valuation Index only, once its history is
  rebuilt on the redistributable price source; the rest of the card stays
  internal.

## 6. Testing

- **equifolio-data:**
  - unit tests for each Valuation Index measure (aggregation, point-in-time
    guard, the financials exclusion), the percentile scoring and the
    labels;
  - for each Fear & Greed signal and the missing-signal confidence rule;
  - endpoint tests for both routes;
  - the backtest script, run once, results committed.
- **equifolio-api:**
  - unit tests for the validation rules in 3.2: a wrong S&P figure, a
    bullet without a source, wrong bullet counts and lengths, and an
    unsourced outside figure;
  - the never-fall-back-to-ungrounded rule;
  - the stale and unavailable freshness thresholds;
  - Eastern-time scheduling across a DST change and a holiday.
- **equifolio-dashboard:**
  - a Playwright spec with a mocked `/api/market/snapshot` covering the
    full, stale, no-AI and missing-index states;
  - a screenshot check at 1440px and 390px with no horizontal scroll.

## 7. Decisions on the open questions

### 7.1 Valuation Index history in the resellable edition

Today's value can be built on resellable inputs. Its percentile scale needs
market values back to 2010, which today come only from Yahoo bars. The
options are:

- (a) keep the index internal-only;
- (b) license or ingest a redistributable historical price source;
- (c) build the history from filings alone at quarter-ends, using the
  share price implied by filed market value of equity. That figure exists
  only in 10-K cover pages, once a year, so it would be a coarser history.

**Decided (2026-10-22): (b).**
- The Valuation Index is first built on Yahoo `eod_bars` for the internal
  edition, so the backtest and the card are not blocked.
- A separate task compares historical US daily price vendors (coverage
  from 2010, delisted symbols included, redistribution terms for derived
  and raw data, cost). The user picks the vendor.
- The history is then rebuilt on that source, the backtest re-run, and
  the index enabled in the resellable edition.

### 7.2 Gemini grounding quota

**Decided (2026-10-22): accepted.** About 15 grounded calls a trading day
is well inside paid-tier limits. The free-tier grounded-request allowance
is checked at implementation; if it is too low, the schedule drops to
hourly.

## 8. Build order

Each phase can ship on its own:

1. **Fear & Greed**:
   - add the series to the EOD ingest;
   - build the compute, table, backfill and endpoint.
2. **AI snapshot**:
   - `generate_grounded`, the job, validation, the table and the endpoint
     (with Fear & Greed and quotes);
   - the dashboard card, with the Valuation Index bar hidden.
3. **Valuation Index**:
   - Fed Board H.15 and BEA GDP ingest (FRED is excluded platform-wide: commercial use needs its consent; see 2026-10-22-news-feed-design.md);
   - fair-value history via `fv-batch`;
   - the measures, the backtest gate, and the table and endpoint;
   - then the bar is turned on.

The work touches `fair_value*`-adjacent code only through `fv-batch` reads;
no change to the fair-value model itself. Compute runs and container
restarts are coordinated with other sessions as usual.
