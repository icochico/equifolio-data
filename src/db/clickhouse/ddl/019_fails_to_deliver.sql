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
-- **`price` is dated by SETTLEMENT, not by trade.** US equities settle T+1, so
-- the price on settlement date D is the close of the preceding *trading* day.
-- Verified against `eod_bars` over August 2026: joined on the settlement date
-- itself the median difference is 0.78% and only 40% agree within half a
-- percent; shifted back one day the median difference is exactly 0.0000% and
-- 96% agree within half a percent. Anything joining this to a trade-date
-- series must shift it, or it silently compares yesterday's price to today's.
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
