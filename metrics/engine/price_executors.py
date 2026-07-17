"""Executors for price-derived (market) analytics.

Unlike executors.py (which reads the quarterly `financials_q`), these read a daily
price series `prices` — one row per (symbol, dt) with columns
`close, adj_close, high, low, volume`, ordered by dt. The same SQL serves equities
(from eod_bars) and crypto (from crypto_ohlcv) — the materialization just points
`prices` at the right table.

Each executor is self-contained (reads `prices`, emits complete SQL), mirroring
executors.py. Trading-day windows: 1w=5, 1m=21, 3m=63, 6m=126, 1y=252.

Run:  python metrics/engine/price_executors.py            # prints return_1m
      python metrics/engine/price_executors.py sma_50
"""
from __future__ import annotations

import sys

_ORD = "PARTITION BY symbol ORDER BY dt"
_WALL = f"{_ORD} ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW"


def _trailing(n: int) -> str:
    return f"{_ORD} ROWS BETWEEN {n - 1} PRECEDING AND CURRENT ROW"


# --- returns / momentum -----------------------------------------------------

_RETURN_BARS = {"return_1d": 1, "return_1w": 5, "return_1m": 21,
                "return_3m": 63, "return_6m": 126, "return_1y": 252}


def _return(mid: str, n: int, col: str = "close") -> str:
    lag = f"lagInFrame({col}, {n}) OVER w_all"
    return (
        f"-- {mid}: {n}-bar return of {col} (percent)\n"
        f"SELECT symbol, dt,\n"
        f"    if(({lag}) > 0, ({col} / ({lag}) - 1) * 100, NULL) AS {mid}\n"
        f"FROM prices\n"
        f"WINDOW w_all AS ({_WALL})\n"
        f"ORDER BY symbol, dt"
    )


def total_return_1y() -> str:
    return _return("total_return_1y", 252, col="adj_close")


def momentum_12_1() -> str:
    l21, l252 = "lagInFrame(close, 21) OVER w_all", "lagInFrame(close, 252) OVER w_all"
    return (
        f"-- momentum_12_1: 12-month return skipping the most recent month (percent)\n"
        f"SELECT symbol, dt,\n"
        f"    if(({l252}) > 0, (({l21}) / ({l252}) - 1) * 100, NULL) AS momentum_12_1\n"
        f"FROM prices\n"
        f"WINDOW w_all AS ({_WALL})\n"
        f"ORDER BY symbol, dt"
    )


# --- moving averages / trend ------------------------------------------------

def _sma(mid: str, n: int) -> str:
    w = _trailing(n)
    return (
        f"-- {mid}: {n}-bar simple moving average of close\n"
        f"SELECT symbol, dt,\n"
        f"    if(count(*) OVER w = {n}, avg(close) OVER w, NULL) AS {mid}\n"
        f"FROM prices\n"
        f"WINDOW w AS ({w})\n"
        f"ORDER BY symbol, dt"
    )


def _price_vs_sma(mid: str, n: int) -> str:
    w = _trailing(n)
    return (
        f"-- {mid}: percent of close above/below its {n}-bar SMA\n"
        f"SELECT symbol, dt,\n"
        f"    if(count(*) OVER w = {n}, (close / (avg(close) OVER w) - 1) * 100, NULL) AS {mid}\n"
        f"FROM prices\n"
        f"WINDOW w AS ({w})\n"
        f"ORDER BY symbol, dt"
    )


# --- 52-week range ----------------------------------------------------------

def _range(mid: str, agg: str, col: str) -> str:
    w = _trailing(252)
    return (
        f"-- {mid}: trailing 52-week {agg} of {col}\n"
        f"SELECT symbol, dt,\n"
        f"    if(count(*) OVER w = 252, {agg}({col}) OVER w, NULL) AS {mid}\n"
        f"FROM prices\n"
        f"WINDOW w AS ({w})\n"
        f"ORDER BY symbol, dt"
    )


def _pct_from_extreme(mid: str, agg: str, col: str) -> str:
    w = _trailing(252)
    return (
        f"-- {mid}: percent of close from trailing 52-week {agg}({col})\n"
        f"SELECT symbol, dt,\n"
        f"    if(count(*) OVER w = 252, (close / ({agg}({col}) OVER w) - 1) * 100, NULL) AS {mid}\n"
        f"FROM prices\n"
        f"WINDOW w AS ({w})\n"
        f"ORDER BY symbol, dt"
    )


# --- volatility -------------------------------------------------------------

def _volatility(mid: str, n: int) -> str:
    w = _trailing(n)
    return (
        f"-- {mid}: annualized stdev of daily log returns over {n} bars (percent)\n"
        f"SELECT symbol, dt,\n"
        f"    if(count(r) OVER w = {n}, stddevSamp(r) OVER w * sqrt(252) * 100, NULL) AS {mid}\n"
        f"FROM (\n"
        f"    SELECT symbol, dt, log(close / (lagInFrame(close, 1) OVER w_all)) AS r\n"
        f"    FROM prices\n"
        f"    WINDOW w_all AS ({_WALL})\n"
        f")\n"
        f"WINDOW w AS ({w})\n"
        f"ORDER BY symbol, dt"
    )


# --- RSI --------------------------------------------------------------------

def rsi_14() -> str:
    w = _trailing(14)
    return (
        "-- rsi_14: Wilder-style RSI over 14 bars (simple average gain/loss)\n"
        "SELECT symbol, dt,\n"
        "    if(count(gain) OVER w = 14,\n"
        "       if((avg(loss) OVER w) = 0, 100,\n"
        "          100 - 100 / (1 + (avg(gain) OVER w) / nullIf(avg(loss) OVER w, 0))),\n"
        "       NULL) AS rsi_14\n"
        "FROM (\n"
        "    SELECT symbol, dt,\n"
        "        greatest(close - (lagInFrame(close, 1) OVER w_all), 0) AS gain,\n"
        "        greatest((lagInFrame(close, 1) OVER w_all) - close, 0) AS loss\n"
        "    FROM prices\n"
        f"    WINDOW w_all AS ({_WALL})\n"
        ")\n"
        f"WINDOW w AS ({w})\n"
        "ORDER BY symbol, dt"
    )


# --- liquidity --------------------------------------------------------------

def avg_volume_30d() -> str:
    w = _trailing(30)
    return (
        "-- avg_volume_30d: 30-bar average share/coin volume\n"
        "SELECT symbol, dt,\n"
        "    if(count(*) OVER w = 30, avg(volume) OVER w, NULL) AS avg_volume_30d\n"
        "FROM prices\n"
        f"WINDOW w AS ({w})\n"
        "ORDER BY symbol, dt"
    )


def avg_dollar_volume_30d() -> str:
    w = _trailing(30)
    return (
        "-- avg_dollar_volume_30d: 30-bar average of close * volume\n"
        "SELECT symbol, dt,\n"
        "    if(count(*) OVER w = 30, avg(close * volume) OVER w, NULL) AS avg_dollar_volume_30d\n"
        "FROM prices\n"
        f"WINDOW w AS ({w})\n"
        "ORDER BY symbol, dt"
    )


def _mk(fn, *args):
    return lambda: fn(*args)


PRICE_EXECUTORS = {mid: _mk(_return, mid, n) for mid, n in _RETURN_BARS.items()}
PRICE_EXECUTORS.update({
    "total_return_1y": total_return_1y,
    "momentum_12_1": momentum_12_1,
    "sma_50": _mk(_sma, "sma_50", 50),
    "sma_200": _mk(_sma, "sma_200", 200),
    "price_vs_sma_50": _mk(_price_vs_sma, "price_vs_sma_50", 50),
    "price_vs_sma_200": _mk(_price_vs_sma, "price_vs_sma_200", 200),
    "high_52w": _mk(_range, "high_52w", "max", "high"),
    "low_52w": _mk(_range, "low_52w", "min", "low"),
    "pct_off_52w_high": _mk(_pct_from_extreme, "pct_off_52w_high", "max", "high"),
    "pct_above_52w_low": _mk(_pct_from_extreme, "pct_above_52w_low", "min", "low"),
    "volatility_30d": _mk(_volatility, "volatility_30d", 30),
    "volatility_1y": _mk(_volatility, "volatility_1y", 252),
    "rsi_14": rsi_14,
    "avg_volume_30d": avg_volume_30d,
    "avg_dollar_volume_30d": avg_dollar_volume_30d,
})


def render(metric_id: str) -> str:
    return PRICE_EXECUTORS[metric_id]()


if __name__ == "__main__":
    mid = sys.argv[1] if len(sys.argv) > 1 else "return_1m"
    print(f"# price-derived metrics: {', '.join(PRICE_EXECUTORS)}\n")
    print(render(mid))
