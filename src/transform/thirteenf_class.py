"""Move 13F rows filed under the wrong listed class of an issuer, after load.

Filers report one class of a dual-class stock under the other's CUSIP. Where
the classes trade far apart the row says which it is: a Berkshire Class A
share is ~$720,000 and a Class B ~$480, so 184,831 "BRK-A" shares worth $89M
are B shares. Vinva's June 2026 13F did exactly that, and with a handful of
small advisers it made Berkshire Class A's institutional flow +25% of its
shares in a quarter.

A row is moved to a sibling class when its own price (value / shares) sits
within 25% of the sibling's market price and the two classes trade at least
3x apart, so the move cannot be a judgement call. The market price of a class
is the median across filers, as `thirteenf_units` measures it. The moved
shares are added to whatever the filer already reports in that class.

Classes that trade close together (Fox's A and B, 8% apart) cannot be told
apart this way; `institutional_ownership_pct` falls back to the classes
combined when their split does not add up.

  python -m src.transform.thirteenf_class [since]
"""
from __future__ import annotations

import math
import sys

_COLUMNS = ["holder_cik", "holder_name", "symbol", "cusip", "issuer", "period_end",
            "shares", "value", "filed"]
#: Listed classes at least this far apart in price can be told apart by it.
PRICE_GAP = 3.0
#: A row priced within this factor of a sibling's market price is that class.
MATCH = 1.25


def misfiled(frame, siblings: dict[str, list[str]]):
    """One quarter's rows for `siblings`' symbols -> (rows to write, keys to
    delete). Rows to write are the destination class's rows with the moved
    shares added; keys are (symbol, holder_cik) of the rows moved. Pure."""
    import polars as pl

    priced = frame.filter((pl.col("shares") > 0) & (pl.col("value") > 0))
    px = dict(priced.group_by("symbol").agg((pl.col("value") / pl.col("shares")).median())
              .rows())
    moves: dict[tuple[int, str], list[dict]] = {}
    gone: list[tuple[str, int]] = []
    for r in priced.iter_rows(named=True):
        own = px.get(r["symbol"])
        if not own:
            continue
        p = r["value"] / r["shares"]
        for other in siblings.get(r["symbol"], []):
            theirs = px.get(other)
            if not theirs or max(own, theirs) / min(own, theirs) < PRICE_GAP:
                continue
            if abs(math.log(p / theirs)) < math.log(MATCH):
                moves.setdefault((r["holder_cik"], other), []).append(r)
                gone.append((r["symbol"], r["holder_cik"]))
                break
    if not moves:
        return frame.head(0), []
    existing = {(r["holder_cik"], r["symbol"]): r for r in frame.iter_rows(named=True)}
    out = []
    for (cik, dest), rows in moves.items():
        base = existing.get((cik, dest))
        if base is not None and (dest, cik) in gone:
            base = None  # the filer's own row in that class is moving away too
        merged = dict(base) if base else {**rows[0], "symbol": dest}
        if base is None:
            merged["shares"] = merged["value"] = 0.0
        merged["shares"] += sum(x["shares"] for x in rows)
        merged["value"] += sum(x["value"] for x in rows)
        out.append({c: merged[c] for c in _COLUMNS})
    return pl.DataFrame(out, schema=frame.select(_COLUMNS).schema), gone


def listed_siblings(ch) -> dict[str, list[str]]:  # pragma: no cover - db
    """symbol -> the issuer's other listed classes, from `class_shares`."""
    by_cik: dict[int, set[str]] = {}
    for sym, cik in ch.query("SELECT symbol, argMax(cik, as_of) FROM class_shares FINAL "
                             "GROUP BY symbol").result_rows:
        by_cik.setdefault(int(cik), set()).add(sym)
    return {s: sorted(syms - {s}) for syms in by_cik.values() if len(syms) > 1 for s in syms}


def repair(ch, since: str = "2023-01-01") -> dict[str, int]:  # pragma: no cover - db
    """Move misfiled rows in every quarter from `since`; returns rows moved."""
    import polars as pl

    siblings = listed_siblings(ch)
    if not siblings:
        return {}
    syms = sorted(siblings)
    periods = [str(r[0]) for r in ch.query(
        "SELECT DISTINCT period_end FROM institutional_holdings "
        "WHERE period_end >= {s:Date} AND period_end <= today() ORDER BY period_end",
        parameters={"s": since}).result_rows]
    done: dict[str, int] = {}
    for pe in periods:
        res = ch.query(f"SELECT {', '.join(_COLUMNS)} FROM institutional_holdings FINAL "
                       "WHERE period_end = {p:Date} AND symbol IN {s:Array(String)}",
                       parameters={"p": pe, "s": syms})
        frame = pl.DataFrame(res.result_rows, schema=_COLUMNS, orient="row")
        if frame.is_empty():
            continue
        write, gone = misfiled(frame, siblings)
        if gone:
            # Delete the moved rows first: a destination row is keyed apart
            # from them, so the insert below is not touched by the delete.
            keys = ", ".join(f"('{s}', {int(c)})" for s, c in sorted(set(gone)))
            ch.command("ALTER TABLE institutional_holdings DELETE "
                       f"WHERE period_end = '{pe}' AND (symbol, holder_cik) IN ({keys}) "
                       "SETTINGS mutations_sync = 1")
            ch.insert("institutional_holdings", write.rows(), column_names=_COLUMNS)
        done[pe] = len(gone)
        print(f"[13f-class] {pe}: {len(gone):,} rows moved to the class they were priced as",
              flush=True)
    return done


if __name__ == "__main__":  # pragma: no cover - operator entry point
    from src.cli import _ch_client

    print(repair(_ch_client(), sys.argv[1] if len(sys.argv) > 1 else "2023-01-01"))
