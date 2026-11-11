"""Share count growth, run in ClickHouse (chdb), on IREN's weighted counts.

A profitable quarter's diluted count adds the shares its convertible notes
would convert into; a loss quarter's leaves them out. IREN's September 2025
quarter was a profit (361.7M diluted, 270.7M basic) and its September 2026
quarter a loss (398.6M both), so diluted on diluted read +10.2% for a count
that grew 47% (its cover count 49.7%). Basic is taken only across such a
profit/loss swing that the cover count confirms, and never for an Up-C.
"""
from __future__ import annotations

import pytest

chdb = pytest.importorskip("chdb")

import executors as E  # noqa: E402

_ENDS = ["2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]


def _series(basic, diluted, ni):
    return list(zip(_ENDS, basic, diluted, ni, strict=True))


# Profit a year ago (convertible shares in diluted), a loss now.
_IREN = _series([270_696_733, 298_027_356, 333_734_176, 362_034_315, 398_557_846],
                [361_680_593, 298_027_356, 333_734_176, 362_034_315, 398_557_846],
                [385e6, -155e6, -248e6, -684e6, -263e6])
# OpFi: an Up-C without a class_shares row, profitable at both ends while its
# units were exchanged into Class A (28M -> 85M basic, 88M -> 86M diluted).
# No profit/loss swing: diluted stays, as before (-3%, not +202%).
_OPFI = _series([28_163_404, 40e6, 55e6, 67_512_878, 85_066_885],
                [88_236_591, 88e6, 87e6, 86_037_151, 85_571_877],
                [41.6e6, 30e6, 30e6, 30e6, 34.5e6])
# An Up-C in class_shares, with a profit/loss swing: still diluted.
_UPCF = _series([30e6, 40e6, 60e6, 80e6, 84e6], [86e6, 40e6, 60e6, 80e6, 84e6],
                [5e6, -1e6, -1e6, -1e6, -2e6])
# Its warrant listing, same issuer (cik 9), no class_shares row of its own.
_UPCF_WT = _UPCF
# No basic count filed: diluted on diluted, as before.
_DIL = _series([None] * 5, [100e6, 101e6, 102e6, 103e6, 110e6], [1e6] * 5)


@pytest.fixture(scope="module")
def growth():
    from chdb import session
    s = session.Session()
    s.query("DROP DATABASE IF EXISTS scg")
    s.query("CREATE DATABASE scg ENGINE = Atomic")
    s.query("USE scg")
    s.query("CREATE TABLE financials_q (symbol String, period_end Date, "
            "shares_basic_on_basis Nullable(Float64), shares_diluted_on_basis Nullable(Float64), "
            "net_income Nullable(Float64)) ENGINE=MergeTree ORDER BY (symbol, period_end)")
    s.query("CREATE TABLE class_shares (symbol String, cik UInt64 DEFAULT 0, shares Float64, "
            "total_shares Float64, as_of Date, filed Date, ingested_at DateTime DEFAULT now()) "
            "ENGINE=ReplacingMergeTree(ingested_at) ORDER BY (symbol, as_of)")
    s.query("CREATE TABLE company_profiles (symbol String, cik UInt64, "
            "ingested_at DateTime DEFAULT now()) "
            "ENGINE=ReplacingMergeTree(ingested_at) ORDER BY symbol")
    s.query("CREATE TABLE financials_std (symbol String, period_end Date, period_type String, "
            "statement String, field String, value Float64, filed Date) "
            "ENGINE=MergeTree ORDER BY (symbol, period_end, field, filed)")

    def cover(sym, d, n):
        return f"('{sym}','{d}','quarterly','dei','shares_outstanding',{n},'{d}')"
    s.query("INSERT INTO financials_std VALUES " + ",".join([
        # IREN's covers: 283.5M on 14 Oct 2025, 424.4M on 30 Oct 2026 (+49.7%).
        cover("IREN", "2025-10-14", 283_465_490), cover("IREN", "2026-10-30", 424_357_383),
        # OpFi's (Class A and V together): 87.3M -> 84.7M.
        cover("OPFI", "2025-10-31", 87_306_132), cover("OPFI", "2026-10-31", 84_729_541),
        cover("UPCF", "2025-10-31", 86e6), cover("UPCF", "2026-10-31", 84e6),
        cover("UPCF-WT", "2025-10-31", 86e6), cover("UPCF-WT", "2026-10-31", 84e6),
        # NOCOV swings like IREN, but its year-ago cover is missing.
        cover("NOCOV", "2026-10-30", 424_357_383),
        # SWAP swings like IREN, and its cover count disagrees with basic.
        cover("SWAP", "2025-10-14", 400e6), cover("SWAP", "2026-10-30", 424_357_383)]))
    s.query("INSERT INTO class_shares (symbol, cik, shares, total_shares, as_of, filed) VALUES "
            "('UPCF', 9, 27e6, 85e6, '2026-10-30', '2026-11-05'), "
            "('IREN', 1878848, 424357381, 424357383, '2026-10-30', '2026-11-05')")
    s.query("INSERT INTO company_profiles (symbol, cik) VALUES "
            "('UPCF', 9), ('UPCF-WT', 9), ('IREN', 1878848), ('OPFI', 1818502)")

    def rows(sym, data):
        def v(x):
            return "NULL" if x is None else x
        return ",".join(f"('{sym}','{d}',{v(b)},{dl},{n})" for d, b, dl, n in data)
    values = ",".join(rows(sym, data) for sym, data in
                      (("IREN", _IREN), ("OPFI", _OPFI), ("UPCF", _UPCF),
                       ("UPCF-WT", _UPCF_WT), ("DIL", _DIL), ("NOCOV", _IREN),
                       ("SWAP", _IREN)))
    s.query(f"INSERT INTO financials_q VALUES {values}")
    out = s.query(f"SELECT symbol, toString(period_end), share_count_growth FROM "
                  f"({E.render('share_count_growth')}) WHERE period_end = '2026-09-30'", "CSV")
    cells = [r.split(",") for r in str(out).strip().splitlines()]
    yield {c[0].strip('"'): float(c[2]) for c in cells}
    s.cleanup()


def test_share_count_growth_is_on_basic_counts_across_a_profit_loss_swing(growth):
    assert growth["IREN"] == pytest.approx((398_557_846 / 270_696_733 - 1) * 100)


def test_an_up_c_without_a_swing_stays_diluted(growth):
    assert growth["OPFI"] == pytest.approx((85_571_877 / 88_236_591 - 1) * 100)


def test_an_up_c_keeps_diluted_through_a_swing_on_every_listing(growth):
    assert growth["UPCF"] == pytest.approx((84 / 86 - 1) * 100)
    assert growth["UPCF-WT"] == pytest.approx((84 / 86 - 1) * 100)


def test_share_count_growth_falls_back_to_diluted_without_basic(growth):
    assert growth["DIL"] == pytest.approx(10.0)


def test_no_switch_without_a_cover_count_at_both_ends(growth):
    assert growth["NOCOV"] == pytest.approx((398_557_846 / 361_680_593 - 1) * 100)


def test_no_switch_where_the_cover_count_disagrees_with_basic(growth):
    assert growth["SWAP"] == pytest.approx((398_557_846 / 361_680_593 - 1) * 100)
