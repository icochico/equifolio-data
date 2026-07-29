# Price feed & the Tier-2 (price-derived) metrics

Two metric families need an equity price series in `eod_bars`:

- **Valuation** (11): `market_cap`, `enterprise_value`, `pe_ratio`, `ev_ebitda`,
  `ev_revenue`, `price_to_sales`, `price_to_book`, `price_to_fcf`, `fcf_yield`,
  `dividend_yield`, `altman_z_score`.
- **Price analytics** (21): returns (1d–1y), total return, momentum, SMA-50/200 +
  price-vs-SMA, 52-week high/low + distance, volatility (30d/1y), RSI-14, avg
  volume / dollar-volume.

Both are wired end-to-end in `compute.materialize`:

- Price-analytics executors read the `prices` view (`SELECT … FROM eod_bars`).
- Valuation executors ASOF-join `eod_bars` to `fundamentals_snapshot` — a
  latest-filed fundamentals grid (shares, net debt, TTM eps/revenue/ebitda/…)
  built from `financials_std`, with `filed <= dt` as the look-ahead guard.

**So the moment `eod_bars` has prices, all 32 metrics materialize** — no further
code changes. Validated in `tests/test_compute.py` (synthetic prices →
`market_cap`, `pe_ratio`, `enterprise_value` computed correctly).

## Enabling the feed

Ingest is provider-agnostic (`src/ingest/eod.py`); pick one with `EOD_PROVIDER`
and load into `eod_bars`:

```bash
export EOD_PROVIDER=tiingo TIINGO_API_KEY=...      # a built adapter
findata ingest eod --cik ... --date $(date +%F)    # -> silver
findata load eod --date $(date +%F)                # -> eod_bars
findata compute-metrics                            # valuation + price metrics light up
```

The `ingest:eod` scheduler job (weekdays 22:30 UTC) does this nightly, and
`findata backfill-crypto` populates crypto price history for the same metrics on
`crypto_ohlcv`.

## The licensing reality

No **free** source may redistribute US equity EOD prices — they are exchange/SIP
licensed. The built adapters (Tiingo, Stooq) are marked `redistributable=False`
and are fine for **development**, not the paid tier. `redistributable_providers()`
is the gate: it returns `[]` until an adapter backed by a **licensed** feed
(Polygon / Databento / EODHD business tier, or Nasdaq Basic / Cboe One) is
registered with `redistributable=True`. Adding one is a ~30-line adapter
(`fetch_raw` + `parse`) — the compute/serving side is already done.
