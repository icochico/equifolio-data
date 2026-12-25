"""Unit repair over loaded 13F rows (one quarter)."""
import pytest

pl = pytest.importorskip("polars")

from src.transform.thirteenf_units import corrected  # noqa: E402


def _row(cik, cusip, shares, value):
    return {"holder_cik": cik, "holder_name": str(cik), "symbol": "", "cusip": cusip,
            "issuer": "", "period_end": "2026-06-30", "shares": float(shares),
            "value": float(value), "filed": "2026-08-14"}


def test_only_the_transposed_and_thousands_filings_come_back_corrected():
    frame = pl.DataFrame([
        _row(1, "037833100", 1000, 289_000), _row(2, "037833100", 4000, 1_156_000),
        _row(1, "925550105", 500, 23_000), _row(2, "925550105", 800, 37_000),
        _row(5, "037833100", 100, 28_900), _row(5, "925550105", 100, 4_600),
        _row(6, "037833100", 200, 57_800), _row(6, "925550105", 300, 13_800),
        _row(3, "037833100", 6_446_426_607, 22_278_223),   # CalSTRS, transposed
        _row(3, "925550105", 12_773_316, 267_504),
        _row(4, "037833100", 10_000, 2_890),               # value in thousands
        _row(4, "925550105", 2_000, 92),
    ])
    got = {(r["holder_cik"], r["cusip"]): (r["shares"], r["value"])
           for r in corrected(frame).to_dicts()}
    assert got == {
        (3, "037833100"): (22_278_223, 6_446_426_607),
        (3, "925550105"): (267_504, 12_773_316),
        (4, "037833100"): (10_000, 2_890_000),
        (4, "925550105"): (2_000, 92_000),
    }


def test_a_row_already_in_dollars_is_not_scaled_with_its_filing():
    """Pacer's BRKB was corrected, then respelled BRK-B; a reload brought the
    rest of the filing back in thousands and the repair made it $68bn."""
    prices = {"084670702": 500.0, "682680103": 87.0, "037833100": 289.0, "925550105": 46.0}
    rows = [_row(c, k, 1000, 1000 * px) for c in (1, 2, 5) for k, px in prices.items()]
    rows += [_row(9, k, 1000, px) for k, px in prices.items() if k != "084670702"]     # in thousands
    rows.append(_row(9, "084670702", 1000, 500_000.0))                                  # already right
    got = {r["cusip"]: r["value"] for r in corrected(pl.DataFrame(rows)).to_dicts()}
    assert got == {k: 1000 * px for k, px in prices.items() if k != "084670702"}
