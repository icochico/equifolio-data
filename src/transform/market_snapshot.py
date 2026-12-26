"""The day's resellable price, and the valuation at it.

The fair value may not read a vendor's price, so it is given one close per
company: IEX's (within ten sessions), else the SEC's fails-to-deliver price
(45 days; a fail prints the prior day's close), else the 13F quarter-end mark
(120 days). `eod_bars`, the vendor's bars, is never read — the app's key is
internal, and every internal reader of `queries.latest_close` gets them first.

The multiples are the metric engine's own expressions (`executors._VALUATION`:
ADS ratio, the cover-page share count unless it is partial, the stale-filing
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
from src import share_classes
from src.load import compute as C

IEX_SESSIONS = 10
#: The ten sessions must also fall within this many calendar days: if the IEX
#: ingest stalls, its last ten sessions on file are old, not current.
IEX_MAX_AGE_DAYS = 16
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
    iex = (
        "  SELECT symbol, max(dt) AS pdt, argMax(close, dt) AS pclose, 'iex' AS src, 0 AS rk\n"
        "  FROM eod_bars_iex FINAL\n"
        f"  WHERE close > 0 AND dt <= {d} AND dt > {d} - {IEX_MAX_AGE_DAYS} AND dt >= (\n"
        "    SELECT min(d) FROM (SELECT DISTINCT dt AS d FROM eod_bars_iex\n"
        f"                        WHERE dt <= {d} ORDER BY d DESC LIMIT {IEX_SESSIONS}))\n"
        "  GROUP BY symbol"
    )
    return (
        "SELECT symbol, argMin(pdt, rk) AS dt, argMin(pclose, rk) AS close,\n"
        "       argMin(src, rk) AS source FROM (\n"
        f"{iex}\n"
        "  UNION ALL\n"
        "  SELECT symbol, max(settlement_date) - 1, argMax(price, settlement_date), 'ftd', 1\n"
        "  FROM fails_to_deliver\n"
        f"  WHERE price > 0 AND settlement_date <= {d} AND settlement_date > {d} - {FTD_DAYS}\n"
        "  GROUP BY symbol\n"
        "  UNION ALL\n"
        f"{share_classes.converted_close_sql(iex, 1.5)}\n"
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
_NET_DEBT = ("coalesce(f.net_debt, 0 - coalesce(f.cash_and_equivalents, 0)"
             " - coalesce(f.short_term_investments, 0))")


def _ev_with_no_debt_as_zero(expr: str) -> str:
    return expr.replace("f.net_debt", _NET_DEBT)


def valuation_sql(as_of: str, non_common: str | None = C.NON_COMMON_SQL) -> str:
    """`non_common` names the tickers that are not common stock
    (`security_lines`); they keep their price and get no market value or
    multiple, which would be the issuer's common share count at a preferred's
    or a warrant's price. None values every ticker."""
    frm = _inline(E._VAL_FROM, "FROM prices AS p", f"FROM ({latest_close_sql(as_of)}) AS p")
    frm = _inline(frm, "SELECT * FROM fundamentals_snapshot",
                  f"SELECT * FROM ({C._fundamentals_snapshot_sql()})")
    frm = _inline(frm, "FROM cover_shares", f"FROM ({C._COVER_SHARES_SQL})")
    common = f" AND p.symbol NOT IN ({non_common})" if non_common else ""

    def fresh(expr: str) -> str:
        recent = f"dateDiff('day', f.filed, p.dt) <= {E.STALE_SNAPSHOT_DAYS}"
        return f"if({recent}{common}, {expr}, NULL)"

    cols = ",\n    ".join(f"{fresh(_ev_with_no_debt_as_zero(E._VALUATION[m]))} AS {c}"
                           for c, m in COLUMNS)
    # When the count the market value is struck on became known: a split after
    # it is not yet in the filed count (`apply_pending_splits`).
    stands = E._cover_stands('f.shares_outstanding', E.COVER, 'f.weighted_basic', E._STALE_COVER)
    known = (f"if({stands}, "
             "c.known, f.filed) AS shares_known")
    return (f"SELECT p.symbol AS symbol, p.close AS price, p.dt AS price_date, "
            f"p.source AS price_source, {known},\n    {cols}\n{frm}")


#: The book lens's columns (DDL 036), appended to every row.
BOOK_LENS_COLUMNS = ("tbvps_common", "rote", "rote_basis", "book_lens_cohort", "justified_ptb",
                     "book_lens_resid_sd")


#: What a pending split leaves unknown: everything struck on the share count.
_ON_SHARE_COUNT = ("market_cap", "enterprise_value", "pe", "ps", "pfcf", "ev_ebitda", "ev_revenue",
                   "price_to_book")


def flag_pending_splits(val, jumps):
    """Withhold the valuation of a company whose price moved by a split ratio
    overnight after its share count was filed.

    Between a split and the next filing IEX's close is post-split while the
    filed count and EPS are pre-split: NVDA's 10-for-1 of June 2024 read 10x
    low on market cap and P/E for eleven weeks. But one overnight move by
    about a split ratio is also what a separation looks like — Corteva fell
    from $77.67 to $12.57 on 1 October 2026 — and rescaling it as a 6-for-1
    split put its market value at $54bn against about $9bn. The price stands;
    market value and the multiples wait for the filing that settles the count,
    and `split_factor` says what moved. `jumps` is (symbol, dt, ratio =
    previous close / close); a move that is no split ratio is a move.
    """
    import polars as pl

    from src.transform.ratings import prices as P

    j = (jumps.with_columns(P._snap(pl.col("ratio")).alias("k"))
         .filter(pl.col("k").is_not_null() & (pl.col("k") != 1.0))
         .join(val.select("symbol", "shares_known", "price_date"), on="symbol")
         .filter((pl.col("dt") > pl.col("shares_known")) & (pl.col("dt") <= pl.col("price_date")))
         .group_by("symbol").agg(pl.col("k").product().alias("split_factor")))
    out = val.join(j, on="symbol", how="left").with_columns(pl.col("split_factor").fill_null(1.0))
    pending = pl.col("split_factor") != 1.0
    return out.with_columns(
        *(pl.when(pending).then(None).otherwise(pl.col(c)).alias(c) for c in _ON_SHARE_COUNT))


def drop_impossible(val):
    """Withhold the valuation of a company whose market value no company has: a
    share count is wrong. The metrics already refuse one outside the registry's
    range, while Berkshire's A shares were served here at $1.05 quadrillion."""
    import polars as pl

    from metrics.engine import registry

    rng = registry.load().metrics["market_cap"].valid_range
    if not rng:
        return val
    wrong = pl.col("market_cap").is_not_null() & ~pl.col("market_cap").is_between(*rng)
    return val.with_columns(
        *(pl.when(wrong).then(None).otherwise(pl.col(c)).alias(c) for c in _ON_SHARE_COUNT))


def lens_or_empty(ch, as_of, val):
    """The book lens's columns, or none at all when building them fails: the
    lens is one input among many, and a failure in its panel must not cost
    every stock its price and multiples for the day."""
    import polars as pl

    from src.transform import book_lens
    try:
        return book_lens.load(ch, as_of, val)
    except Exception as exc:  # noqa: BLE001 - logged; the snapshot stands without the lens
        print(f"[market-snapshot] book lens failed, written without it: {str(exc)[:200]}", flush=True)
        return pl.DataFrame(schema={"symbol": pl.Utf8, "tbvps_common": pl.Float64, "rote": pl.Float64,
                                    "rote_basis": pl.Utf8, "book_lens_cohort": pl.Utf8,
                                    "justified_ptb": pl.Float64, "book_lens_resid_sd": pl.Float64})


def build(ch, as_of: date) -> int:  # pragma: no cover - db
    """Write today's snapshot rows; the number written."""
    import polars as pl

    from src.transform import revenue_forecast
    from src.transform.ratings import features, prices

    sql = valuation_sql(as_of.isoformat(), C._non_common_sql(ch))
    if not C._has_table(ch, "class_shares"):
        sql = C.without_class_shares(sql)
    sql = share_classes.with_covers(ch, sql)
    val = pl.from_arrow(ch.query_arrow(sql)).with_columns(
        pl.col("shares_known").cast(pl.Date), pl.col("price_date").cast(pl.Date))
    jumps, _ = prices.load_jumps(ch, as_of - timedelta(days=200))
    val = drop_impossible(flag_pending_splits(val, jumps))
    rets, mkt = features.load_returns_store(ch, as_of - timedelta(days=400)).returns()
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
        "volatility_1y", "forward_revenue_growth", "forward_revenue_source", "split_factor"]
    # The book lens for banks, lenders, brokers and insurers (book_lens.py),
    # on the same price and share count as the multiples above.
    lens = lens_or_empty(ch, as_of, val.select("symbol", "price", "market_cap"))
    df = df.join(lens, on="symbol", how="left").with_columns(
        pl.col("rote_basis").fill_null(""), pl.col("book_lens_cohort").fill_null(""))
    cols += list(BOOK_LENS_COLUMNS)
    df = df.select(cols)
    ch.insert_arrow("market_snapshot", df.to_arrow())
    return df.height
