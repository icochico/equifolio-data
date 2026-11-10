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

    def rows(sym, data):
        return ",".join(f"('{sym}','{d}',{'NULL' if b is None else b},{dl})" for d, b, dl in data)
    s.query(f"INSERT INTO financials_q VALUES {rows('IREN', _IREN)},{rows('DIL', _DIL_ONLY)}")
    out = s.query(f"SELECT symbol, toString(period_end), share_count_growth FROM "
                  f"({E.render('share_count_growth')}) WHERE period_end = '2026-09-30'", "CSV")
    cells = [r.split(",") for r in str(out).strip().splitlines()]
    yield {c[0].strip('"'): float(c[2]) for c in cells}
    s.cleanup()


def test_share_count_growth_is_on_basic_counts(growth):
    assert growth["IREN"] == pytest.approx((398_557_846 / 270_696_733 - 1) * 100)


def test_share_count_growth_falls_back_to_diluted_without_basic(growth):
    assert growth["DIL"] == pytest.approx(10.0)
