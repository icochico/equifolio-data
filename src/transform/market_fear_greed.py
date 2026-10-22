"""A market-wide Fear & Greed Index: six signals, each scored against its own past.

The per-stock index (`api/fear_greed.py`) borrowed CNN's method and dropped its
market-only indicators; this puts them back. Each signal is a percentile of its
own trailing three years (756 sessions, at least 252), the equal-weighted
average is the score, and the labels are the per-stock index's.

| signal           | measures                                        | greed when |
|------------------|-------------------------------------------------|------------|
| momentum_125d    | S&P 500 vs its 125-session average              | above      |
| strength_52w     | share near a 52-week high minus share near a low| high       |
| breadth_200d     | share of stocks above their 200-session average | high       |
| vix_vs_50d       | VIX vs its 50-session average                   | below      |
| put_call_oi      | put / call open interest, summed                | low        |
| safe_haven_20d   | SPY's 20-session return minus IEF's             | high       |

Four choices the spec left open:

* Strength and breadth come from `eod_bars`, not `price_analytics`, which only
  reaches back to 2024 while the history starts in 2012.
* Their universe, and the options signal's, is the 500 most-traded stocks by
  20-session dollar volume on each date: point-in-time without share-count
  history. A date with fewer than 400 leaves strength and breadth empty.
* Put/call is a ratio of sums, so a thinly traded chain cannot swing it.
* A signal missing on a date is missing, not carried forward: yesterday's VIX
  standing in for today's would be a reading nobody took.

Nothing here is redistributable: the inputs are Yahoo bars and Cboe delayed
quotes (registered as `market_fear_greed` in `api/licensing.py`).
"""
from __future__ import annotations

import math

from src.api import fear_greed as fg

#: Sessions of history each percentile is taken against, and the fewest that
#: make one meaningful. Three years spans more than one mood; one is the floor.
WINDOW = 756
MIN_HISTORY = 252

SIGNALS: tuple[fg.Component, ...] = (
    fg.Component("momentum_125d", "S&P 500 vs 125-day average", True, "market"),
    fg.Component("strength_52w", "52-week highs minus lows", True, "market"),
    fg.Component("breadth_200d", "Stocks above 200-day average", True, "market"),
    # A VIX above its own recent average is the market paying up for protection.
    fg.Component("vix_vs_50d", "VIX vs 50-day average", False, "market"),
    fg.Component("put_call_oi", "Put/call open interest", False, "market"),
    fg.Component("safe_haven_20d", "Stocks minus bonds, 20 days", True, "market"),
)

#: The signals the API can move during the session from live index quotes; the
#: other three are measured over the whole universe and stay at the last close.
LIVE_KEYS = ("momentum_125d", "vix_vs_50d", "safe_haven_20d")


def score_rows(rows: list[dict], start: str) -> list[dict]:
    """A reading for every row dated `start` or later. Pure.

    `rows` is oldest-first, one per session, with `dt` and the six signal keys
    (None where unmeasured). Each row is scored against the WINDOW sessions
    before it and nothing after, so a past reading is the one that would have
    been shown that day.
    """
    out = []
    for i, row in enumerate(rows):
        if str(row["dt"]) < start:
            continue
        past = rows[max(0, i - WINDOW):i]
        scored, missing, rec = [], [], {"dt": row["dt"]}
        for comp in SIGNALS:
            value = row.get(comp.key)
            history = [r[comp.key] for r in past if r.get(comp.key) is not None]
            s = fg.score_component(comp, value, history, MIN_HISTORY) if value is not None else None
            rec[comp.key] = value
            rec[f"{comp.key}_score"] = s.score if s else None
            if s:
                scored.append(s)
            elif value is None:
                missing.append(comp.label)
            else:
                missing.append(f"{comp.label} (only {len(history)} sessions of history)")
        score = round(sum(s.score for s in scored) / len(scored), 1) if scored else None
        rec.update(score=score, label=fg.label_for(score) if score is not None else "Unavailable",
                   confidence=round(100.0 * len(scored) / len(SIGNALS), 1), missing=missing,
                   observations={s.key: s.observations for s in scored})
        out.append(rec)
    return out


def _level(quotes: dict, symbol: str) -> float | None:
    v = quotes.get(symbol)
    return float(v) if v is not None and math.isfinite(v) and v > 0 else None


def live_signals(bars: dict[str, list[float]], quotes: dict[str, float]) -> dict[str, float | None]:
    """The three index signals with live levels standing in for today's close. Pure.

    `bars` holds each series' last closes oldest-first, today excluded (adjusted
    closes: the adjustment runs backwards, so a live price continues them). A
    level that is missing, zero, negative or not finite leaves its signal None.
    """
    def vs_avg(symbol: str, n: int) -> float | None:
        level, past = _level(quotes, symbol), bars.get(symbol, [])
        if level is None or len(past) < n - 1:
            return None
        window = past[-(n - 1):] + [level]
        return level / (sum(window) / n) - 1

    def ret_20(symbol: str) -> float | None:
        level, past = _level(quotes, symbol), bars.get(symbol, [])
        return level / past[-20] - 1 if level is not None and len(past) >= 20 else None

    spy, ief = ret_20("SPY"), ret_20("IEF")
    return {"momentum_125d": vs_avg("^GSPC", 125), "vix_vs_50d": vs_avg("^VIX", 50),
            "safe_haven_20d": spy - ief if spy is not None and ief is not None else None}


def apply_live(rows: list[dict], live: dict, today: str) -> list[dict]:
    """`rows` with today's live signals in place. Pure; the input is not changed.

    If the last stored session is today, its live signals are replaced; if not,
    a row for today is appended carrying the last close's universe signals. A
    live signal that could not be computed keeps the stored value.
    """
    if not rows:
        return []
    out = [dict(r) for r in rows]
    if str(out[-1]["dt"]) != today:
        out.append({**out[-1], "dt": today})
    out[-1].update({k: v for k, v in live.items() if k in LIVE_KEYS and v is not None})
    return out


# --- ClickHouse ---------------------------------------------------------------

#: The universe for strength, breadth and put/call: this many stocks by
#: 20-session average dollar volume, and the fewest for which those two
#: signals mean anything.
UNIVERSE_N = 500
UNIVERSE_MIN = 400

#: Calendar days of bars read before the first session a query measures: the
#: 252-session window plus holidays.
_LOOKBACK_DAYS = 400
#: Calendar days of signals read before the first session `build` scores, so
#: that session has WINDOW sessions behind it.
_HISTORY_DAYS = 1200
#: Sessions measured per query, so a backfill from 2012 is not one window
#: function over every stock's whole history.
_CHUNK_DAYS = 730

SIGNAL_COLUMNS = ("dt",) + tuple(c.key for c in SIGNALS) + ("universe_n",)


def signals_sql(start: str, end: str) -> str:
    """One row per ^GSPC session in [start, end]: dt, the six raw signals,
    universe_n. A signal whose inputs are missing that session is NULL."""
    lo = f"toDate('{start}') - {_LOOKBACK_DAYS}"
    span = f"dt BETWEEN toDate('{start}') AND toDate('{end}')"
    return f"""
WITH bars AS (
    SELECT symbol, dt, close, adj_close, volume FROM eod_bars FINAL
    WHERE dt BETWEEN {lo} AND toDate('{end}') AND close > 0
),
idx AS (
    SELECT symbol, dt, close, adj_close,
           avg(close) OVER w125 AS avg125, count() OVER w125 AS n125,
           avg(close) OVER w50 AS avg50, count() OVER w50 AS n50,
           first_value(adj_close) OVER w21 AS adj20, count() OVER w21 AS n21
    FROM bars WHERE symbol IN ('^GSPC', '^VIX', 'SPY', 'IEF')
    WINDOW w125 AS (PARTITION BY symbol ORDER BY dt ROWS BETWEEN 124 PRECEDING AND CURRENT ROW),
           w50 AS (PARTITION BY symbol ORDER BY dt ROWS BETWEEN 49 PRECEDING AND CURRENT ROW),
           w21 AS (PARTITION BY symbol ORDER BY dt ROWS BETWEEN 20 PRECEDING AND CURRENT ROW)
),
stk AS (
    SELECT symbol, dt, adj_close,
           avg(close * volume) OVER w20 AS dv20,
           avg(adj_close) OVER w200 AS sma200,
           max(adj_close) OVER w252 AS hi252, min(adj_close) OVER w252 AS lo252,
           count() OVER w252 AS n252
    FROM bars
    WHERE NOT startsWith(symbol, '^') AND symbol NOT IN ('SPY', 'IEF')
      AND symbol NOT IN (SELECT ticker FROM fund_tickers)
    WINDOW w20 AS (PARTITION BY symbol ORDER BY dt ROWS BETWEEN 19 PRECEDING AND CURRENT ROW),
           w200 AS (PARTITION BY symbol ORDER BY dt ROWS BETWEEN 199 PRECEDING AND CURRENT ROW),
           w252 AS (PARTITION BY symbol ORDER BY dt ROWS BETWEEN 251 PRECEDING AND CURRENT ROW)
),
uni AS (
    SELECT dt, symbol, adj_close, sma200, hi252, lo252 FROM stk
    WHERE {span} AND n252 = 252
    ORDER BY dt, dv20 DESC LIMIT {UNIVERSE_N} BY dt
),
u AS (
    SELECT dt, count() AS n,
           (countIf(adj_close >= 0.95 * hi252) - countIf(adj_close <= 1.05 * lo252)) / n AS strength,
           countIf(adj_close > sma200) / n AS breadth
    FROM uni GROUP BY dt
),
opt AS (
    SELECT o.dt AS dt, sum(o.put_open_interest) / nullIf(sum(o.call_open_interest), 0) AS pc
    FROM (SELECT * FROM options_sentiment FINAL WHERE {span}) AS o
    INNER JOIN uni ON uni.symbol = o.symbol AND uni.dt = o.dt
    GROUP BY o.dt
),
g AS (SELECT dt, if(n125 = 125, close / avg125 - 1, NULL) AS momentum
      FROM idx WHERE symbol = '^GSPC' AND {span}),
v AS (SELECT dt, if(n50 = 50, close / avg50 - 1, NULL) AS vix FROM idx WHERE symbol = '^VIX'),
s AS (SELECT dt, if(n21 = 21, adj_close / adj20 - 1, NULL) AS r FROM idx WHERE symbol = 'SPY'),
b AS (SELECT dt, if(n21 = 21, adj_close / adj20 - 1, NULL) AS r FROM idx WHERE symbol = 'IEF')
SELECT g.dt AS dt,
       g.momentum AS momentum_125d,
       if(ifNull(u.n, 0) >= {UNIVERSE_MIN}, u.strength, NULL) AS strength_52w,
       if(ifNull(u.n, 0) >= {UNIVERSE_MIN}, u.breadth, NULL) AS breadth_200d,
       v.vix AS vix_vs_50d,
       opt.pc AS put_call_oi,
       s.r - b.r AS safe_haven_20d,
       toUInt32(ifNull(u.n, 0)) AS universe_n
FROM g
LEFT JOIN v ON v.dt = g.dt
LEFT JOIN s ON s.dt = g.dt
LEFT JOIN b ON b.dt = g.dt
LEFT JOIN u ON u.dt = g.dt
LEFT JOIN opt ON opt.dt = g.dt
ORDER BY dt
SETTINGS join_use_nulls = 1
"""


def _as_rows(result_rows, columns) -> list[dict]:
    def clean(v):
        return None if isinstance(v, float) and not math.isfinite(v) else v
    return [dict(zip(columns, map(clean, r), strict=True)) for r in result_rows]


def load_signals(ch, start, end) -> list[dict]:
    """The raw signals for every session in [start, end], oldest first, read in
    chunks of _CHUNK_DAYS."""
    from datetime import timedelta

    out, lo = [], start
    while lo <= end:
        hi = min(end, lo + timedelta(days=_CHUNK_DAYS - 1))
        out += _as_rows(ch.query(signals_sql(lo.isoformat(), hi.isoformat())).result_rows,
                        SIGNAL_COLUMNS)
        lo = hi + timedelta(days=1)
    for r in out:
        r["dt"] = str(r["dt"])
    return out


STORED_COLUMNS = (("dt", "score", "label", "confidence")
                  + tuple(x for c in SIGNALS for x in (c.key, f"{c.key}_score")) + ("universe_n",))


def build(ch, as_of, start=None) -> int:  # noqa: ANN001 - clickhouse-connect client
    """Score every session from `start` (default: two weeks back, which heals a
    short gap) to `as_of` and write them. Returns rows written."""
    from datetime import date, timedelta

    start = start or as_of - timedelta(days=14)
    rows = load_signals(ch, start - timedelta(days=_HISTORY_DAYS), as_of)
    universe = {r["dt"]: r["universe_n"] for r in rows}
    scored = score_rows(rows, start.isoformat())
    if not scored:
        return 0
    data = [[date.fromisoformat(r["dt"]) if k == "dt" else
             universe[r["dt"]] if k == "universe_n" else r[k] for k in STORED_COLUMNS]
            for r in scored]
    ch.insert("market_fear_greed", data, column_names=list(STORED_COLUMNS))
    return len(data)


def read_rows(ch, days: int, today) -> list[dict]:
    """The stored readings of the last `days` calendar days before `today`
    (inclusive), oldest first."""
    sql = (f"SELECT {', '.join(STORED_COLUMNS)} FROM market_fear_greed FINAL "
           f"WHERE dt > toDate('{today.isoformat()}') - {int(days)} "
           f"AND dt <= toDate('{today.isoformat()}') ORDER BY dt")
    rows = _as_rows(ch.query(sql).result_rows, STORED_COLUMNS)
    for r in rows:
        r["dt"] = str(r["dt"])
    return rows


def read_bars(ch, today) -> dict[str, list[float]]:
    """Each index series' last 125 adjusted closes before `today`, oldest first:
    what `live_signals` continues with today's live levels."""
    sql = ("SELECT symbol, arrayMap(x -> x.2, arraySort(groupArray((dt, adj_close)))) FROM ("
           "  SELECT symbol, dt, adj_close FROM eod_bars FINAL "
           "  WHERE symbol IN ('^GSPC', '^VIX', 'SPY', 'IEF') AND adj_close > 0 "
           f"   AND dt < toDate('{today.isoformat()}') AND dt >= toDate('{today.isoformat()}') - 260 "
           "  ORDER BY dt DESC LIMIT 125 BY symbol) GROUP BY symbol")
    return {sym: [float(x) for x in closes] for sym, closes in ch.query(sql).result_rows}
