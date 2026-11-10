"""Share count growth, run in ClickHouse (chdb), on IREN's weighted counts.

A profitable quarter's diluted count adds the shares its convertible notes
would convert into; a loss quarter's leaves them out. IREN's September 2025
quarter was a profit (361.7M diluted, 270.7M basic) and its September 2026
quarter a loss (398.6M both), so diluted on diluted read +10.2% for a count
that grew 47%.
"""
from __future__ import annotations

import pytest

chdb = pytest.importorskip("chdb")

import executors as E  # noqa: E402

# (period_end, basic, diluted)
_IREN = [("2025-09-30", 270_696_733, 361_680_593), ("2025-12-31", 298_027_356, 298_027_356),
         ("2026-03-31", 333_734_176, 333_734_176), ("2026-06-30", 362_034_315, 362_034_315),
         ("2026-09-30", 398_557_846, 398_557_846)]
# An Up-C: Class A (basic) grows as LLC units are exchanged, the diluted count
# (Class A and units) does not. Its ratio holds, so diluted stays.
_UPC = [("2025-09-30", 50e6, 100e6), ("2025-12-31", 55e6, 100e6), ("2026-03-31", 60e6, 101e6),
        ("2026-06-30", 65e6, 101e6), ("2026-09-30", 51e6, 101e6)]
# The same flip at a company whose listed Class A is a minority of its shares
# (an Up-C, in class_shares): Class A grows as units are exchanged.
_UPC_FLIP = [("2025-09-30", 30e6, 86e6), ("2025-12-31", 40e6, 40e6), ("2026-03-31", 60e6, 60e6),
             ("2026-06-30", 80e6, 80e6), ("2026-09-30", 84e6, 84e6)]
# No basic count filed: diluted on diluted, as before.
_DIL_ONLY = [("2025-09-30", None, 100e6), ("2025-12-31", None, 101e6), ("2026-03-31", None, 102e6),
             ("2026-06-30", None, 103e6), ("2026-09-30", None, 110e6)]


@pytest.fixture(scope="module")
def growth():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS scg")
    s.query("CREATE DATABASE scg ENGINE = Atomic")
    s.query("USE scg")
    s.query("CREATE TABLE financials_q (symbol String, period_end Date, "
            "shares_basic_on_basis Nullable(Float64), shares_diluted_on_basis Nullable(Float64)) "
            "ENGINE=MergeTree ORDER BY (symbol, period_end)")
    s.query("CREATE TABLE class_shares (symbol String, cik UInt64 DEFAULT 0, shares Float64, "
            "total_shares Float64, as_of Date, filed Date, ingested_at DateTime DEFAULT now()) "
            "ENGINE=ReplacingMergeTree(ingested_at) ORDER BY (symbol, as_of)")
    s.query("INSERT INTO class_shares (symbol, shares, total_shares, as_of, filed) VALUES "
            "('UPCF', 27e6, 85e6, '2026-10-30', '2026-11-05'), "
            "('IREN', 424357381, 424357383, '2026-10-30', '2026-11-05')")

    def rows(sym, data):
        return ",".join(f"('{sym}','{d}',{'NULL' if b is None else b},{dl})" for d, b, dl in data)
    values = ",".join(rows(sym, data) for sym, data in
                      (("IREN", _IREN), ("DIL", _DIL_ONLY), ("UPC", _UPC),
                                       ("UPCF", _UPC_FLIP)))
    s.query(f"INSERT INTO financials_q VALUES {values}")
    out = s.query(f"SELECT symbol, toString(period_end), share_count_growth FROM "
                  f"({E.render('share_count_growth')}) WHERE period_end = '2026-09-30'", "CSV")
    cells = [r.split(",") for r in str(out).strip().splitlines()]
    yield {c[0].strip('"'): float(c[2]) for c in cells}
    s.cleanup()


def test_share_count_growth_is_on_basic_counts(growth):
    assert growth["IREN"] == pytest.approx((398_557_846 / 270_696_733 - 1) * 100)


def test_share_count_growth_falls_back_to_diluted_without_basic(growth):
    assert growth["DIL"] == pytest.approx(10.0)


def test_share_count_growth_stays_diluted_where_dilution_holds(growth):
    assert growth["UPC"] == pytest.approx(1.0)


def test_an_up_c_keeps_diluted_through_a_flip(growth):
    assert growth["UPCF"] == pytest.approx((84 / 86 - 1) * 100)
