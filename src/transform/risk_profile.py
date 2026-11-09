"""Risk profile of a stock from its daily closes: returns, volatility, beta,
drawdown and correlation.

Pure functions over `(date, close)` series; the caller supplies IEX closes
(redistributable), already split-adjusted and sorted by date.

A window of N bars needs N+1 closes (the return over N bars is
`close[-1] / close[-1-N] - 1`). A field is None when fewer than MIN_COVERAGE of
the closes it needs exist; between that and the full count it is computed from
what there is.
"""
from __future__ import annotations

import math
from datetime import date
from statistics import mean, stdev

Bar = tuple[date, float]

WINDOWS = {"1m": 21, "3m": 63, "6m": 126}
MIN_COVERAGE = 0.9
TRADING_DAYS = 252


def split_adjust(closes: list[Bar], splits: list[tuple[date, float]]) -> list[Bar]:
    """Put as-traded closes on today's basis: each close dated before a split
    is divided by that split's ratio."""
    out = []
    for d, close in closes:
        for split_date, ratio in splits:
            if d < split_date:
                close /= ratio
        out.append((d, close))
    return out


def _enough(have: int, needed: int) -> bool:
    return have >= math.ceil(MIN_COVERAGE * needed)


def _window_return(closes: list[Bar], bars: int) -> float | None:
    if not _enough(len(closes), bars + 1):
        return None
    n = min(bars, len(closes) - 1)
    return closes[-1][1] / closes[-1 - n][1] - 1


def _log_returns(values: list[float]) -> list[float]:
    return [math.log(b / a) for a, b in zip(values, values[1:])]


def _aligned_returns(a: list[Bar], b: list[Bar], bars: int) -> tuple[list[float], list[float]] | None:
    """Daily log returns of both series on the dates present in both, over the
    last `bars` returns; None when there is too little overlap."""
    bd = dict(b)
    common = [(d, c, bd[d]) for d, c in a if d in bd][-(bars + 1):]
    if not _enough(len(common), bars + 1):
        return None
    return (_log_returns([c[1] for c in common]), _log_returns([c[2] for c in common]))


def _beta(rs: list[float], rb: list[float]) -> float | None:
    if len(rs) < 2:
        return None
    ms, mb = mean(rs), mean(rb)
    var = sum((x - mb) ** 2 for x in rb)
    if var == 0:
        return None
    return sum((x - mb) * (y - ms) for x, y in zip(rb, rs)) / var


def _corr(rs: list[float], ra: list[float]) -> float | None:
    if len(rs) < 2:
        return None
    ms, ma = mean(rs), mean(ra)
    vs = sum((x - ms) ** 2 for x in rs)
    va = sum((x - ma) ** 2 for x in ra)
    if vs == 0 or va == 0:
        return None
    return sum((x - ms) * (y - ma) for x, y in zip(rs, ra)) / math.sqrt(vs * va)


def _max_drawdown(closes: list[Bar], bars: int) -> float | None:
    window = [c for _, c in closes[-(bars + 1):]]
    if not _enough(len(window), bars + 1):
        return None
    peak, worst = window[0], 0.0
    for c in window:
        peak = max(peak, c)
        worst = min(worst, c / peak - 1)
    return worst


def profile(closes: list[Bar], bench: list[Bar], against: list[Bar] | None = None) -> dict:
    """Risk profile of `closes` against the benchmark `bench`; `corr_6m` is
    added only when `against` (another series) is given."""
    n6 = WINDOWS["6m"]
    out: dict = {f"return_{k}": _window_return(closes, n) for k, n in WINDOWS.items()}

    own = [c for _, c in closes[-(n6 + 1):]]
    out["volatility_6m"] = (
        stdev(_log_returns(own)) * math.sqrt(TRADING_DAYS)
        if _enough(len(own), n6 + 1) and len(own) > 2
        else None
    )
    pair = _aligned_returns(closes, bench, n6)
    out["beta_6m"] = _beta(*pair) if pair else None
    out["max_drawdown_6m"] = _max_drawdown(closes, n6)
    if against is not None:
        pair = _aligned_returns(closes, against, n6)
        out["corr_6m"] = _corr(*pair) if pair else None
    out["as_of"] = closes[-1][0] if closes else None
    out["bars"] = len(closes)
    return out
