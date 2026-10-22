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
