# Volatility: what the dashboard needs and what we have

Raised by the Stock Overview volatility panel (stock-comparison-api
`GET /api/stocks/volatility`), which replicates Robinhood's layout: a headline
volatility, its position in a 52-week range, a rank and a percentile, and a
plain-English expected price range.

Robinhood builds all of that on **implied** volatility. We can only build part
of it, so the panel currently ships on realized volatility with today's IV shown
alongside. This document records why, and what findata would need to close the
gap.

## What the panel needs

| Field | Source today | findata status |
| --- | --- | --- |
| 30-day realized vol | computed in stock-comparison-api from its own daily closes | `volatility_30d` exists but is stale — see below |
| 1-year realized vol | same | `volatility_1y`, same problem |
| 52-week range, rank, percentile of realized vol | same, from a rolling series | derivable from the above once they are current |
| Current implied vol | CBOE delayed chains, at-the-money ~30 DTE | **not ingested** |
| IV 52-week range, IV rank, IV percentile | **nothing** | **not ingested** |

## Gap 1 — the realized-vol metrics are stale and thinly covered

`volatility_30d` and `volatility_1y` are defined in
`metrics/registry/market.yaml` and have been computed historically:

```
metric           rows      symbols   first        latest
volatility_30d   684,402   2,191     1980-06-17   2026-08-14
volatility_1y    310,078   1,375     1981-05-05   2026-08-14
```

Two problems make them unusable for the panel as it stands:

- **No recent observations.** NVDA has zero `volatility_30d` rows in the
  trailing 52 weeks, so a rank or percentile against the past year cannot be
  computed from findata at all. This is a consequence of bounding the metric
  window and reducing recompute frequency; volatility is a daily metric and
  loses its meaning when sampled sparsely.
- **Coverage misses names that have prices.** IREN has 1,189 rows in
  `eod_bars` (2021-11-17 → 2026-08-14) and *zero* rows in `metric_values`. The
  inputs are present; the metric was never computed for it.

Because of this the consumer computes realized vol itself, from its own SQLite
price history — which is also a day fresher (2026-08-27 vs findata's
2026-08-14). That duplication is the thing worth removing.

**Work item:** recompute `volatility_30d` / `volatility_1y` daily over the
trailing ~14 months for every symbol that has sufficient `eod_bars`, rather
than for the subset currently covered. The window only needs to be long enough
to support a 52-week distribution of a 30-bar metric — about 282 bars.

## Gap 2 — no implied-volatility history anywhere

IV rank and IV percentile are the two fields the panel cannot honestly show.
They need a year of daily IV observations, and:

- CBOE's free delayed feed publishes only the **current** chain. It has no
  history endpoint.
- No free provider licenses historical IV. The paid ones (ORATS, IVolatility,
  Polygon's options tier) all do, and all charge for it.

So the only route is to start recording it. IV is cheap to snapshot: one ATM
straddle reading per symbol per day is a single float, and the chain is already
being fetched by the options screener for its own purposes.

**Work item:** add an `implied_volatility` daily series.

- Ingest: one row per symbol per trading day — `symbol`, `dt`, `iv_30d`
  (at-the-money, nearest expiry to 30 DTE, call/put average), and ideally
  `iv_term` for a couple of other horizons.
- Source: CBOE delayed chains, the same ones
  `stock-comparison-api/src/services/cboe.rs` already parses. The ATM
  extraction logic is in `src/services/volatility.rs::atm_iv` and can be
  ported.
- Scope: the optionable universe only. Most listed symbols have no chain, and
  a null row per day for them is noise.
- Payoff: after ~12 months the panel can switch its range bar from realized to
  implied and match Robinhood exactly. Before that, it is partially useful
  immediately — even three months of history supports a percentile with a
  stated window.

Note this is a **forward-only** dataset. Nothing backfills it, so the clock
starts when the job is first scheduled. That argues for starting it early even
though nothing consumes it yet.

## Deliberate non-goal

Do not derive IV rank from realized-vol history as a stand-in. They are
different quantities — implied is the market's forward price of risk, realized
is what already happened, and they diverge most exactly when the panel matters
most (before earnings, during a squeeze). A rank computed from one and labelled
as the other would be wrong in the cases a user is most likely to be checking.
