"""13F rows filed under the wrong listed class, moved by their price."""
import polars as pl

from src.transform.thirteenf_class import misfiled

COLS = ["holder_cik", "holder_name", "symbol", "cusip", "issuer", "period_end", "shares", "value",
        "filed"]
SIB = {"BRK-A": ["BRK-B"], "BRK-B": ["BRK-A"], "FOXA": ["FOX"], "FOX": ["FOXA"]}


def frame(*rows):
    return pl.DataFrame([dict(zip(COLS, r, strict=True)) for r in rows], schema={
        "holder_cik": pl.Int64, "holder_name": pl.Utf8, "symbol": pl.Utf8, "cusip": pl.Utf8,
        "issuer": pl.Utf8, "period_end": pl.Utf8, "shares": pl.Float64, "value": pl.Float64,
        "filed": pl.Utf8})


def row(cik, sym, shares, price):
    return (cik, f"M{cik}", sym, sym, "BERKSHIRE", "2026-06-30", shares, shares * price,
            "2026-08-14")


def test_b_shares_filed_as_a_move_to_b_and_add_to_what_is_there():
    f = frame(row(1, "BRK-A", 100, 720_000), row(2, "BRK-A", 50, 715_000),
              row(3, "BRK-A", 10, 725_000),
              row(4, "BRK-B", 1_000, 480), row(5, "BRK-B", 2_000, 482),
              # Vinva: B shares under the A CUSIP, and B shares of its own too
              row(9, "BRK-A", 184_831, 481), row(9, "BRK-B", 5_000, 480))
    write, gone = misfiled(f, SIB)
    assert gone == [("BRK-A", 9)]
    assert write.height == 1
    w = write.row(0, named=True)
    assert (w["symbol"], w["holder_cik"], w["shares"]) == ("BRK-B", 9, 189_831)


def test_classes_priced_close_together_are_left_alone():
    f = frame(row(1, "FOXA", 100, 52), row(2, "FOXA", 100, 51), row(3, "FOX", 100, 48),
              row(4, "FOX", 100, 47), row(9, "FOXA", 5_000, 48))
    assert misfiled(f, SIB)[1] == []
