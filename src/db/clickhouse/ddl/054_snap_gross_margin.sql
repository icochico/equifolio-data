-- Each company's gross margin as /peers compares it (DATA-P-05; see 052 for
-- how a snapshot refreshes). /peers ranked every company of the universe by
-- it, and computed it with a window function over every gross-margin row of
-- every company on each call.
--
-- The median of the last four quarters, not the latest one. A single quarter
-- can be a one-off: Cerebras' June 2026 quarter carried its IPO's stock
-- compensation in cost of revenue and printed 14% against 31-45% before it,
-- and its peers became foundries and packagers. A filer with no quarterly
-- margins (an annual-only foreign filer) keeps its latest annual one.
CREATE MATERIALIZED VIEW IF NOT EXISTS snap_gross_margin
REFRESH EVERY 15 MINUTE OFFSET 11 MINUTE RANDOMIZE FOR 2 MINUTE
ENGINE = MergeTree ORDER BY symbol
AS SELECT symbol, if(countIf(period_type = 'quarterly') > 0,
              quantileExactIf(0.5)(value, period_type = 'quarterly' AND rn <= 4),
              argMaxIf(value, dt, period_type = 'annual')) AS gm
FROM (SELECT symbol, dt, period_type, value,
             row_number() OVER (PARTITION BY symbol, period_type ORDER BY dt DESC) AS rn
      FROM metric_values WHERE metric = 'gross_margin' AND isFinite(value))
GROUP BY symbol;
