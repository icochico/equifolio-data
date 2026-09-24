-- SEC fails-to-deliver: a settlement-failure balance AND a closing price.
--
-- Twice a month the SEC publishes every security with an open fails balance in
-- NSCC's CNS system, one row per security per settlement date:
--   SETTLEMENT DATE|CUSIP|SYMBOL|QUANTITY (FAILS)|DESCRIPTION|PRICE
--
-- The file was already downloaded and parsed for its CUSIP->ticker map, and
-- the other two columns were discarded. They are worth keeping for opposite
-- reasons:
--
-- * `price` is a closing price published by the SEC itself, so it is public
--   domain and redistributable. Every other price on this platform is
--   vendor-scraped and may be displayed but not resold, which puts 69% of the
--   serving layer off limits to a paying customer. This does not replace
--   `eod_bars` — see the coverage note below — but it does give a resellable
--   mark for anything struck at a point in time.
-- * `quantity` is settlement failures, which is short-adjacent and public
--   domain where FINRA short interest is neither. It is NOT short interest and
--   must never be presented as it: a fail is a delivery that did not happen,
--   not a position anyone holds.
--
-- **Coverage is a side effect of trading, not a register.** A security with no
-- settlement fails on a date simply is not listed. Across August 2026: 14,810
-- distinct symbols over 21 settlement days, median 5,743 symbols a day, but
-- only 1.6% of symbols appear on all 21 — MSFT 21/21, NVDA 18/21, AAPL 15/21,
-- P 5/21. So this is a dense sampling for liquid names and a sparse one
-- otherwise. It cannot feed a moving average, an RSI or a realised
-- volatility, all of which need a contiguous series and would be silently
-- wrong on a 60%-populated one.
--
-- **`price` is the close of the day BEFORE the settlement date.** Verified
-- against `eod_bars`: joined on the settlement date itself the median
-- difference is 0.78% and only 40% agree within half a percent; shifted back
-- one day the median difference is exactly 0.0000%. Anything joining this to a
-- trade-dated series must shift it, or it silently compares yesterday's price
-- to today's and nothing about the result looks wrong.
--
-- The shift is ONE day and does not track the settlement cycle, which is the
-- tempting explanation and the wrong one. US equities moved from T+2 to T+1 in
-- May 2024, so a settlement-derived offset would have been two days before
-- that date and one after. It is not: over 2023 Q1, squarely in the T+2 era,
-- the one-day shift still gives a median difference of exactly 0 (84.5% within
-- half a percent) while the two-day shift gives 1.19% (27.2%). Whatever the
-- SEC stamps these rows with, it is the prior day's close throughout. Do not
-- "fix" the shift when a settlement convention changes.
--
-- **February to April 2020 are missing, and that is upstream.** The SEC 404s
-- those six half-month files; every neighbouring month is present. It is the
-- worst possible gap — the COVID crash is exactly when fails data is most
-- interesting — so it is recorded here rather than left to be discovered as
-- an apparent quiet spell. Coverage is Sept 2017 onward; the monthly files
-- do not exist before that, and mid-2009 to Aug 2017 is unpublished at any
-- path. The 2004 to mid-2009 era exists as quarterly FOIA archives in a
-- different format, not ingested here.
--
-- The sort key carries `cusip`: a ticker can be reassigned, and two securities
-- sharing a symbol on one date are two rows, not one filed twice.
CREATE TABLE IF NOT EXISTS fails_to_deliver (
    symbol LowCardinality(String),
    cusip FixedString(9),
    settlement_date Date,
    quantity UInt64,                    -- shares failing to deliver (CNS)
    price Float64,                      -- SEC-published close that day
    description String,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, settlement_date, cusip);
