-- 13F option positions (putCall rows), kept apart from institutional_holdings.
--
-- A put is not a holding. Stored in `institutional_holdings` it would put a
-- manager betting against a company into that company's holder list and
-- inflate its institutional ownership, which is why both 13F parsers drop
-- these rows from that table. They are still worth keeping: 13F covers long
-- positions only and Form SHO will keep manager-level shorts confidential
-- until 2028, so a disclosed put is the closest US filings come to naming who
-- is positioned against an issuer.
--
-- **The sort key carries put_call**, for the reason insider_transactions'
-- carries code and price: one manager genuinely holds shares, puts *and*
-- calls on the same issuer in the same quarter, and those are three positions,
-- not one row filed three times. `institutional_holdings` orders on
-- (symbol, period_end, holder_cik), so folding options in there would have
-- collapsed them to whichever arrived last — silently, on a background merge.
--
-- `shares` is the number of underlying shares the contracts cover, as filed.
-- It is not a share count the manager owns and must never be summed with one.
CREATE TABLE IF NOT EXISTS institutional_option_positions (
    holder_cik UInt64, holder_name LowCardinality(String),
    symbol LowCardinality(String), cusip FixedString(9),
    issuer String,
    period_end Date,
    put_call LowCardinality(String),            -- 'Put' | 'Call', as filed
    shares Float64,                             -- underlying shares covered
    value Float64,
    filed Date, ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, period_end, holder_cik, put_call);
