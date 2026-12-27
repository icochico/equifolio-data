"""What a manager did between two filings: one definition, for the nightly
summary and for the pages. Pure polars over `investor_positions` rows.

Shares are compared after splits, and at the filers' middle price, so a
position spread over two CUSIPs (a company that changed its own) is one
position and a split is not a purchase.
"""
from __future__ import annotations

import polars as pl

#: Under half a percent of a position is dividends reinvested and rounding.
STILL = 0.005


def _keyed(df: pl.DataFrame, names: pl.DataFrame) -> pl.DataFrame:
    df = df.drop("symbol").join(names, on="cusip", how="left").with_columns(pl.col("symbol").fill_null(""))
    return df.with_columns(pl.when(pl.col("symbol") != "").then(pl.col("symbol")).otherwise(pl.col("cusip")).alias("key"))


def _names(prev: pl.DataFrame, cur: pl.DataFrame) -> pl.DataFrame:
    """One ticker a security, the later filing's: a company that changed ticker
    (PSKY, then SKYD) was neither sold nor bought."""
    both = pl.concat([f.select("cusip", "symbol", pl.lit(i).alias("late")) for i, f in enumerate((prev, cur))])
    return (both.filter(pl.col("symbol") != "").group_by("cusip", "symbol", "late").len()
            .sort("late", "len", "symbol").group_by("cusip").agg(pl.col("symbol").last()))


def changes(prev: pl.DataFrame, cur: pl.DataFrame, before: pl.DataFrame, after: pl.DataFrame) -> pl.DataFrame:
    """Rows (holder_cik, key, ...) of every position in either filing.

    `prev`/`cur`: holder_cik, cusip, symbol, issuer, shares, value.
    `before`: cusip, split, move, basis from the earlier quarter to the later.
    `after`: cusip, px at the later quarter's end.
    action: new, added, trimmed, held, sold, or gone when nobody reports the
    security any more, which is an acquisition or a delisting and not a sale.
    """
    names = _names(prev, cur)
    p = _keyed(prev, names).join(before.select("cusip", "split", "move", "basis"), on="cusip", how="left").with_columns(
        pl.col("split").fill_null(1.0), pl.col("move").fill_null(0.0), pl.col("basis").fill_null("gone"))
    p = (p.join(after.select("cusip", "px"), on="cusip", how="left")
         .with_columns((pl.col("shares") * pl.col("split")).alias("then"))
         .group_by("holder_cik", "key").agg(
             pl.col("symbol").first(), pl.col("issuer").first(), pl.col("cusip").first(),
             pl.col("then").sum().alias("shares_before"), pl.col("value").sum().alias("value_before"),
             (pl.col("then") * pl.col("px")).sum().alias("still_worth"),
             (~pl.col("basis").is_in(["gone", "quote"])).any().alias("alive")))
    c = (_keyed(cur, names).join(after.select("cusip", "px"), on="cusip", how="left")
         .group_by("holder_cik", "key").agg(
             pl.col("symbol").first(), pl.col("issuer").first(), pl.col("cusip").first(), pl.col("shares").sum(),
             pl.col("value").sum(), (pl.col("shares") * pl.col("px")).sum().alias("worth")))
    j = c.join(p, on=["holder_cik", "key"], how="full", coalesce=True, suffix="_p").with_columns(
        *[pl.coalesce(k, f"{k}_p").alias(k) for k in ("symbol", "issuer", "cusip")],
        *[pl.col(k).fill_null(0.0) for k in ("shares", "value", "worth", "shares_before", "value_before", "still_worth")])
    ratio = pl.col("worth") / pl.col("still_worth") - 1
    held = (pl.col("shares") > 0) & (pl.col("shares_before") > 0)
    return j.with_columns(
        pl.when(pl.col("shares_before") == 0).then(pl.lit("new"))
        .when((pl.col("shares") == 0) & ~pl.col("alive").fill_null(True)).then(pl.lit("gone"))
        .when(pl.col("shares") == 0).then(pl.lit("sold"))
        .when(ratio > STILL).then(pl.lit("added")).when(ratio < -STILL).then(pl.lit("trimmed"))
        .otherwise(pl.lit("held")).alias("action"),
        pl.when(held).then(ratio * 100).alias("change_pct"),
        # What was bought or sold, at the later quarter's price.
        pl.when(pl.col("alive").fill_null(True)).then(pl.col("worth") - pl.col("still_worth")).otherwise(0.0).alias("traded"),
    ).drop([f"{k}_p" for k in ("symbol", "issuer", "cusip")])


def summarise(ch: pl.DataFrame) -> pl.DataFrame:
    """Per holder: counts by action, and turnover: half of what was bought and
    sold, over the average value of the two filings."""
    n = {a: (pl.col("action") == a).sum().alias(f"{a}_count") for a in ("new", "added", "trimmed", "sold")}
    return ch.group_by("holder_cik").agg(
        *n.values(), pl.col("value").sum().alias("value"), pl.col("value_before").sum().alias("value_prior"),
        pl.col("traded").abs().sum().alias("_t")).with_columns(
        pl.when((pl.col("value") > 0) & (pl.col("value_prior") > 0))
        .then(pl.col("_t") / 2 / ((pl.col("value") + pl.col("value_prior")) / 2) * 100).alias("turnover_pct")).drop("_t")
