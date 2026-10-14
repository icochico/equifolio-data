"""The day's resellable price, and the valuation at it.

The fair value may not read a vendor's price, so it is given one close per
company: IEX's (within ten sessions), else the SEC's fails-to-deliver price
(45 days; a fail prints the prior day's close), else the 13F quarter-end mark
(120 days). `eod_bars`, the vendor's bars, is never read — the app's key is
internal, and every internal reader of `queries.latest_close` gets them first.

The multiples are the metric engine's own expressions (`executors._VALUATION`:
ADS ratio, the larger of diluted and cover-page shares, the stale-filing
guard). The engine computes them over a `prices` view it re-points at each
compute batch, so a reader can never use that view. Here every relation is
inlined, and the price relation is the one above.

Volatility is the ratings' (a year of resellable monthly closes, split-aware),
so the fit, the ratings and the fair value read one series. Forward revenue
growth is `revenue_forecast`'s: filed guidance, else a faded trailing rate.
"""
from __future__ import annotations

from datetime import date, timedelta

from metrics.engine import executors as E
from src.load import compute as C

IEX_SESSIONS = 10
FTD_DAYS = 45
MARK_DAYS = 120

#: Snapshot column <- engine metric id.
COLUMNS = (("market_cap", "market_cap"), ("enterprise_value", "enterprise_value"),
           ("pe", "pe_ratio"), ("ps", "price_to_sales"), ("pfcf", "price_to_fcf"),
           ("ev_ebitda", "ev_ebitda"), ("ev_revenue", "ev_revenue"),
           ("price_to_book", "price_to_book"))


def latest_close_sql(as_of: str) -> str:
    """(symbol, dt, close, source): each symbol's latest resellable close."""
    d = f"toDate('{as_of}')"
    return (
        "SELECT symbol, argMin(pdt, rk) AS dt, argMin(pclose, rk) AS close,\n"
        "       argMin(src, rk) AS source FROM (\n"
        "  SELECT symbol, max(dt) AS pdt, argMax(close, dt) AS pclose, 'iex' AS src, 0 AS rk\n"
        "  FROM eod_bars_iex FINAL\n"
        f"  WHERE close > 0 AND dt <= {d} AND dt >= (\n"
        "    SELECT min(d) FROM (SELECT DISTINCT dt AS d FROM eod_bars_iex\n"
        f"                        WHERE dt <= {d} ORDER BY d DESC LIMIT {IEX_SESSIONS}))\n"
        "  GROUP BY symbol\n"
        "  UNION ALL\n"
        "  SELECT symbol, max(settlement_date) - 1, argMax(price, settlement_date), 'ftd', 1\n"
        "  FROM fails_to_deliver\n"
        f"  WHERE price > 0 AND settlement_date <= {d} AND settlement_date > {d} - {FTD_DAYS}\n"
        "  GROUP BY symbol\n"
        "  UNION ALL\n"
        "  SELECT symbol, max(dt), argMax(close, dt), '13f_mark', 2 FROM price_marks FINAL\n"
        f"  WHERE close > 0 AND dt <= {d} AND dt > {d} - {MARK_DAYS}\n"
        "  GROUP BY symbol\n"
        ") GROUP BY symbol"
    )


def _inline(frm: str, target: str, replacement: str) -> str:
    if target not in frm:
        # A silent miss would leave a batch-scoped view in the query.
        raise RuntimeError(f"executors._VAL_FROM no longer contains {target!r}")
    return frm.replace(target, replacement)


#: The engine's net debt is NULL when no debt line is filed, which is how a
#: debt-free company files: Lemonade and Fluence had no enterprise value, so
#: no EV/Sales for the forward arm. As the backtest reads it, no debt line is
#: no debt, and the cash still comes off.
_NET_DEBT = "coalesce(f.net_debt, 0 - coalesce(f.cash_and_equivalents, 0))"


def _ev_with_no_debt_as_zero(expr: str) -> str:
    return expr.replace("f.net_debt", _NET_DEBT)


def valuation_sql(as_of: str) -> str:
    frm = _inline(E._VAL_FROM, "FROM prices AS p", f"FROM ({latest_close_sql(as_of)}) AS p")
    frm = _inline(frm, "SELECT * FROM fundamentals_snapshot",
                  f"SELECT * FROM ({C._fundamentals_snapshot_sql()})")
    frm = _inline(frm, "FROM cover_shares", f"FROM ({C._COVER_SHARES_SQL})")

    def fresh(expr: str) -> str:
        return f"if(dateDiff('day', f.filed, p.dt) <= {E.STALE_SNAPSHOT_DAYS}, {expr}, NULL)"

    cols = ",\n    ".join(f"{fresh(_ev_with_no_debt_as_zero(E._VALUATION[m]))} AS {c}"
                           for c, m in COLUMNS)
    return (f"SELECT p.symbol AS symbol, p.close AS price, p.dt AS price_date, "
            f"p.source AS price_source,\n    {cols}\n{frm}")


def build(ch, as_of: date) -> int:  # pragma: no cover - db
    """Write today's snapshot rows; the number written."""
    import polars as pl

    from src.transform import revenue_forecast
    from src.transform.ratings import features, prices

    val = pl.from_arrow(ch.query_arrow(valuation_sql(as_of.isoformat())))
    store = features.load_store(ch, as_of - timedelta(days=400))
    rets, mkt = store.returns()
    vol = prices.price_features(rets, as_of, mkt).select(
        "symbol", pl.col("sigma_1y").alias("volatility_1y"))
    fwd = pl.DataFrame(revenue_forecast.load(ch, as_of),
                       schema={"symbol": pl.Utf8, "forward_revenue_growth": pl.Float64,
                               "forward_revenue_source": pl.Utf8})
    df = (val.with_columns(pl.col("symbol").cast(pl.Utf8), pl.col("price_source").cast(pl.Utf8))
          .join(vol, on="symbol", how="left").join(fwd, on="symbol", how="left")
          .with_columns(pl.lit(as_of).alias("as_of"),
                        pl.col("forward_revenue_source").fill_null(""),
                        pl.col("price_source").fill_null("")))
    cols = ["symbol", "as_of", "price", "price_date", "price_source"] + [c for c, _ in COLUMNS] + [
        "volatility_1y", "forward_revenue_growth", "forward_revenue_source"]
    df = df.select(cols)
    ch.insert_arrow("market_snapshot", df.to_arrow())
    return df.height
